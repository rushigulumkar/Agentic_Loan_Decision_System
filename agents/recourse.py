"""Bounded, evidence-backed loan scenarios verified by the authoritative engine."""
from __future__ import annotations
import copy
import itertools
import math
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from agents.decision_engine import ROOT, REQUIRED_CHECKS, normalize_evidence, parse_record, project_record
from agents.rag_agent import retrieve_feature_guidelines
from rules.policy_evidence import EvidenceResult, digest, validate_result


class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False,str_strip_whitespace=True)


class Limits(Strict):
    minimum_amount_inr:float=Field(gt=0)
    maximum_tenure_months:int=Field(ge=6,le=360)
    tenure_extensions:tuple[int,...]
    maximum_age_at_maturity:float=Field(gt=18,le=100)
    maximum_foir_pct:float=Field(gt=0,le=100)
    minimum_monthly_surplus_inr:float=Field(ge=0)
    amount_step_inr:float=Field(gt=0)
    maximum_debt_quote_age_days:int=Field(ge=0,le=90)

    @model_validator(mode="after")
    def valid_steps(self):
        if not self.tenure_extensions or any(n<0 for n in self.tenure_extensions) or len(self.tenure_extensions)>5:
            raise ValueError("Use up to five nonnegative tenure extensions")
        return self


class RecoursePolicy(Strict):
    version:str
    maximum_evaluations:int=Field(ge=1,le=24)
    maximum_options:int=Field(ge=1,le=10)
    products:dict[str,Limits]


class DebtPayoff(Strict):
    debt_id:str=Field(min_length=1,max_length=128)
    settlement_amount_inr:float=Field(gt=0)
    prepayment_fee_inr:float=Field(default=0,ge=0)
    released_monthly_payment_inr:float=Field(gt=0)
    quoted_on:date
    evidence_ref:str=Field(min_length=1,max_length=512)
    verified_by_caller:bool=False


class RecourseRequest(Strict):
    request_id:str=Field(min_length=8,max_length=128)
    expected_version:int=Field(ge=1)
    minimum_net_disbursement_inr:float=Field(gt=0)
    maximum_monthly_emi_inr:float|None=Field(default=None,gt=0)
    available_cash_inr:float=Field(default=0,ge=0)
    cash_evidence_ref:str|None=Field(default=None,min_length=1,max_length=512)
    minimum_cash_reserve_inr:float=Field(default=0,ge=0)
    debt_payoffs:list[DebtPayoff]=Field(default_factory=list,max_length=4)

    @model_validator(mode="after")
    def unique_debts(self):
        if len({d.debt_id for d in self.debt_payoffs})!=len(self.debt_payoffs):
            raise ValueError("Each debt may be settled only once")
        if self.minimum_cash_reserve_inr>self.available_cash_inr:
            raise ValueError("Cash reserve exceeds available cash")
        return self


def load_policy():
    return RecoursePolicy.model_validate_json((ROOT/"rules/recourse_policy.json").read_text(encoding="utf-8"))


def verify_limits(application,limits):
    values={"RECOURSE_LIMITS":limits.model_dump(mode="json")}
    raw=retrieve_feature_guidelines(application,rule_values=values)
    if raw.get("retrieval_status")!="complete":raise ValueError("Reviewed recourse limits are unavailable")
    evidence=EvidenceResult.model_validate(raw["evidence_result"])
    if evidence.context.product!=application["loan_type"]:raise ValueError("Wrong recourse product")
    validate_result(evidence,values)
    if any(b.source_type!="LENDER_POLICY" for b in evidence.bindings if b.rule=="RECOURSE_LIMITS"):
        raise ValueError("Search constraints must be a reviewed lender policy")
    return evidence


def cost(application,metrics,payoffs=()):
    principal=float(application["requested_amount_inr"])
    months=int(application["tenure_months"])
    fees=float(application.get("processing_fee_inr") or 0)+float(application.get("other_charges_inr") or 0)
    if fees<0 or fees>=principal or not math.isfinite(fees):raise ValueError("Invalid fee assumptions")
    total=metrics.proposed_emi_inr*months
    # Fees are assumed deducted from disbursement, rather than counted twice.
    return {"principal_inr":principal,"tenure_months":months,"annual_rate_pct":application["interest_rate_annual_pct"],
        "monthly_emi_inr":metrics.proposed_emi_inr,"foir_pct":metrics.foir_total_obligations_pct,
        "monthly_surplus_inr":application["monthly_income_inr"]-application["existing_monthly_obligations_inr"]-metrics.proposed_emi_inr,
        "estimated_total_instalments_inr":total,"estimated_interest_inr":max(0,total-principal),
        "assumed_fees_inr":fees,"estimated_credit_cost_inr":max(0,total-principal)+fees,
        "net_disbursement_inr":principal-fees,
        "debt_settlement_cash_inr":sum(d.settlement_amount_inr+d.prepayment_fee_inr for d in payoffs),
        "released_monthly_debt_payment_inr":sum(d.released_monthly_payment_inr for d in payoffs)}


def candidate_application(base,amount,months,released):
    candidate=copy.deepcopy(base)
    candidate.update(requested_amount_inr=amount,tenure_months=months,
        existing_monthly_obligations_inr=base["existing_monthly_obligations_inr"]-released)
    for key in ("proposed_emi_inr","foir_total_obligations_pct","ltv_ratio","sanctioned_amount_inr","apr_pct"):
        candidate.pop(key,None)
    return candidate


def generate_recourse(application,prior_response,request,evaluator,*,policy=None,limit_verifier=verify_limits,candidate_preparer=None):
    deadline=time.monotonic()+80
    policy=policy or load_policy()
    base=copy.deepcopy(application)
    report={"status":"NO_VERIFIED_OPTIONS","request_id":request.request_id,"policy_version":policy.version,
        "policy_sha256":digest(policy.model_dump(mode="json")),"base_decision_id":prior_response["decision_record"]["decision_id"],
        "generated_at":datetime.now(timezone.utc).isoformat(),"options":[],"trials":[],"conditions":[],
        "evaluated":0,"searched":0,"search_exhaustive":False,
        "assumptions":["Fixed nominal interest rate and unchanged absolute fees; fees deducted from disbursement.",
            "Rate is held constant for estimates; floating-rate resets are not modeled.",
            "Existing-debt lifetime interest savings are unknown and excluded from interest comparisons.",
            "Amounts are INR; EMI totals are estimates before lender rounding or revised pricing.",
            "Scenario approvals are conditional simulations, not sanctioned loans or proof of actual debt settlement."]}
    if prior_response["decision_record"].get("decision_source")=="HUMAN":
        report.update(status="HUMAN_REVIEW_REQUIRED",conditions=["A completed human decision requires a reviewer-led new assessment."])
        return report
    product=base.get("loan_type")
    if product not in policy.products:
        report.update(status="UNSUPPORTED_PRODUCT",conditions=["No reviewed recourse search profile exists for this product."])
        return report
    limits=policy.products[product]
    try:
        normalized,metrics,issues=normalize_evidence(base,list(policy.products))
    except (ValueError,ArithmeticError,TypeError):
        report.update(status="EVIDENCE_REQUIRED",conditions=["Affordability inputs could not be calculated; corrected evidence is required."])
        return report
    if issues:
        report.update(status="EVIDENCE_REQUIRED",conditions=[c.message for c in issues])
        return report
    if any(base.get(key) is None for key in ("processing_fee_inr","other_charges_inr")):
        report.update(status="PRICING_EVIDENCE_REQUIRED",conditions=["Explicit processing fees and other charges, including confirmed zeroes, are required for cost and net-proceeds verification."])
        return report
    try:
        evidence=limit_verifier(normalized,limits)
        validate_result(evidence,{"RECOURSE_LIMITS":limits.model_dump(mode="json")})
        report["limits_evidence"]=evidence.model_dump(mode="json")
        baseline_cost=cost(normalized,metrics)
    except (ValueError,KeyError,OSError):
        report.update(status="POLICY_REVIEW_REQUIRED",conditions=["Reviewed lender recourse constraints and valid pricing evidence are required."])
        return report
    report["baseline_cost"]=baseline_cost
    today=evidence.context.as_of
    if today!=datetime.now(timezone.utc).date():
        report.update(status="POLICY_REVIEW_REQUIRED",conditions=["Recourse needs current policy evidence."])
        return report
    debts=[]
    for debt in request.debt_payoffs:
        age=(today-debt.quoted_on).days
        if not debt.verified_by_caller or not request.cash_evidence_ref or not 0<=age<=limits.maximum_debt_quote_age_days:
            report["conditions"].append(f"Debt {debt.debt_id}: current verified payoff quote and independent cash evidence required.")
        else:debts.append(debt)
    combos=[()]+[combo for n in range(1,len(debts)+1) for combo in itertools.combinations(debts,n)]
    plans={}
    fees=baseline_cost["assumed_fees_inr"]
    for combo in combos:
        released=sum(d.released_monthly_payment_inr for d in combo)
        cash=sum(d.settlement_amount_inr+d.prepayment_fee_inr for d in combo)
        if released>normalized["existing_monthly_obligations_inr"] or cash>request.available_cash_inr-request.minimum_cash_reserve_inr:continue
        obligations=normalized["existing_monthly_obligations_inr"]-released
        maximum_emi=min(normalized["monthly_income_inr"]*limits.maximum_foir_pct/100-obligations,
            normalized["monthly_income_inr"]-obligations-limits.minimum_monthly_surplus_inr,
            request.maximum_monthly_emi_inr or float("inf"))
        if maximum_emi<=0:continue
        for extension in sorted(set(limits.tenure_extensions)):
            months=int(normalized["tenure_months"])+extension
            if months>limits.maximum_tenure_months or normalized["age_years"]+months/12>limits.maximum_age_at_maturity:continue
            rate=normalized["interest_rate_annual_pct"]/1200
            affordable=maximum_emi*months if rate==0 else maximum_emi*(-math.expm1(-months*math.log1p(rate)))/rate
            top=min(normalized["requested_amount_inr"],math.floor(affordable/limits.amount_step_inr)*limits.amount_step_inr)
            amounts={top,*[math.floor(normalized["requested_amount_inr"]*factor/limits.amount_step_inr)*limits.amount_step_inr for factor in (1,.9,.75,.5)]}
            amounts.update(math.floor(top*factor/limits.amount_step_inr)*limits.amount_step_inr for factor in (.9,.75,.5))
            for amount in sorted(amounts,reverse=True):
                if amount>top or amount<limits.minimum_amount_inr or amount-fees<request.minimum_net_disbursement_inr:continue
                if amount==normalized["requested_amount_inr"] and not extension and not combo:continue
                candidate=candidate_application(base,amount,months,released)
                if candidate_preparer is not None:
                    try:
                        candidate=candidate_preparer(candidate)
                    except ValueError:
                        continue
                    amount=candidate["requested_amount_inr"]
                aligned,calculated,errors=normalize_evidence(candidate,list(policy.products))
                if errors:continue
                costs=cost(aligned,calculated,combo)
                if costs["net_disbursement_inr"]<request.minimum_net_disbursement_inr:continue
                if costs["foir_pct"]>limits.maximum_foir_pct+1e-8 or costs["monthly_surplus_inr"]<limits.minimum_monthly_surplus_inr-1e-8:continue
                strategy=tuple(name for name,changed in (("AMOUNT",amount<normalized["requested_amount_inr"]),("TENURE",extension>0),("DEBT",bool(combo))) if changed)
                key=(amount,months,tuple(d.debt_id for d in combo))
                plans[key]=(strategy,candidate,costs,combo)
    report["searched"]=len(plans)
    buckets={}
    for plan in plans.values():buckets.setdefault(plan[0],[]).append(plan)
    for bucket in buckets.values():bucket.sort(key=lambda p:(-p[2]["principal_inr"],p[2]["debt_settlement_cash_inr"],p[2]["tenure_months"]))
    ordered=[]
    while any(buckets.values()):
        for strategy in sorted(buckets,key=lambda value:(len(value),value)):
            if buckets[strategy]:ordered.append(buckets[strategy].pop(0))
    pinned_versions=None
    for strategy,candidate,costs,combo in ordered[:policy.maximum_evaluations]:
        if time.monotonic()>=deadline:
            report["conditions"].append("Verification time budget reached; only completed scenarios are shown.")
            break
        # The complete authoritative pipeline is the sole verifier; no heuristic approval.
        try:
            raw=evaluator.evaluate_application(copy.deepcopy(candidate))
        except Exception:
            report["evaluated"]+=1
            report["trials"].append({"application":candidate,"cost":costs,"verification_error":"Required evaluation unavailable"})
            continue
        from api.routes.evaluate import _normalize_to_schema
        from api.schemas import FinalDecisionResponse
        verified=FinalDecisionResponse(**_normalize_to_schema(raw,base["application_id"])).model_dump(mode="json")
        record=parse_record(verified["decision_record"])
        record=record.model_copy(update={"purpose":"RECOURSE_SCENARIO"})
        verified=FinalDecisionResponse(**_normalize_to_schema(project_record(record,
            risk=verified["risk_assessment"],compliance=verified["compliance_result"]),base["application_id"])).model_dump(mode="json")
        report["evaluated"]+=1
        report["trials"].append({"application":candidate,"cost":costs,"verification_response":verified})
        if record.policy_evidence and (record.policy_evidence.snapshot_sha256!=evidence.snapshot_sha256 or record.policy_evidence.context!=evidence.context):
            report.update(status="ASSESSMENT_CHANGED",options=[],conditions=["Policy evidence changed during search; request a new assessment."])
            return report
        if record.model_version!="unavailable" and record.preprocessing_version!="unavailable":
            versions=(record.policy_version,record.model_version,record.preprocessing_version)
            if pinned_versions is None:pinned_versions=versions
            if versions!=pinned_versions:
                report.update(status="ASSESSMENT_CHANGED",options=[],conditions=["Assessment artifacts changed during the search; request a new assessment."])
                return report
        if record.decision!="APPROVED" or record.decision_source!="AUTOMATED" or any(c.status!="PASS" for c in record.checks) or not REQUIRED_CHECKS.issubset(c.name for c in record.checks):continue
        if record.policy_evidence is None or record.policy_evidence.snapshot_sha256!=evidence.snapshot_sha256 or record.policy_evidence.context!=evidence.context:continue
        if record.financial_metrics is None or not math.isclose(record.financial_metrics.proposed_emi_inr,costs["monthly_emi_inr"],abs_tol=.005):continue
        cash=record.cashflow_assessment
        if cash:
            # Quotes cannot erase observed debt. Use the engine's verified cash-flow
            # basis for final costs, including living expenses and stressed surplus.
            verified_basis={**candidate,"monthly_income_inr":cash.monthly_income_inr,
                "existing_monthly_obligations_inr":cash.monthly_obligations_inr}
            costs=cost(verified_basis,record.financial_metrics,combo)
            costs["monthly_surplus_inr"]=cash.disposable_before_emi_inr-record.financial_metrics.proposed_emi_inr
            costs["living_expenses_inr"]=cash.living_expenses_inr
            costs["minimum_stressed_surplus_inr"]=min(s.disposable_after_emi_inr for s in cash.stress_tests)
            if costs["monthly_surplus_inr"]<limits.minimum_monthly_surplus_inr:continue
        elif not math.isclose(record.financial_metrics.foir_total_obligations_pct,costs["foir_pct"],abs_tol=.0001):continue
        option={"option_id":record.decision_id,"status":"VERIFIED_CONDITIONAL","strategy":list(strategy),
            "scenario_application":candidate,
            "changes":{key:{"from":normalized[key],"to":candidate[key]} for key in
                ("requested_amount_inr","tenure_months","existing_monthly_obligations_inr") if candidate[key]!=normalized[key]},
            "cost":costs,"interest_change_inr":costs["estimated_interest_inr"]-baseline_cost["estimated_interest_inr"],
            "funding_reduction_inr":normalized["requested_amount_inr"]-costs["principal_inr"],
            "payoff_debt_ids":[d.debt_id for d in combo],"payoff_evidence_refs":[d.evidence_ref for d in combo],
            "verification_response":verified,
            "remaining_conditions":["Obtain a revised lender quote, APR and Key Fact Statement for the changed terms.",
                "Reconfirm pricing, fees, bureau, income, identity and policy applicability before a fresh live assessment.",
                "This scenario does not change the existing decision or guarantee a future approval."]}
        if combo:option["remaining_conditions"].append("Pay the quoted debts from independently available cash; obtain closure/EMI-release evidence and updated obligations before applying.")
        if costs["estimated_interest_inr"]>baseline_cost["estimated_interest_inr"]:
            option["cost_explanation"]="The lower monthly instalment increases estimated total interest by INR %.2f."%option["interest_change_inr"]
        else:option["cost_explanation"]="Estimated interest changes by INR %.2f; net funding is INR %.2f and independent debt-settlement cash is INR %.2f."%(option["interest_change_inr"],costs["net_disbursement_inr"],costs["debt_settlement_cash_inr"])
        report["options"].append(option)
    report["options"]=report["options"][:policy.maximum_options]
    report["unresolved_reason_codes"]=sorted({code for trial in report["trials"]
        if trial.get("verification_response",{}).get("decision")!="APPROVED"
        for code in trial.get("verification_response",{}).get("decision_record",{}).get("reason_codes",[])})
    if not report["options"]:
        report["conditions"].extend(sorted({reason for trial in report["trials"]
            for reason in trial.get("verification_response",{}).get("decision_record",{}).get("reasons",[])})[:5])
    report["status"]="VERIFIED_OPTIONS" if report["options"] else "NO_VERIFIED_OPTIONS"
    report["conditions"].append("Search is bounded; absence of an option does not establish that no feasible loan exists.")
    if base.get("cashflow_evidence_id"):
        report["conditions"].append("Observed recurring debt remains payable until authenticated updated evidence verifies its release; a payoff quote alone cannot reduce the cash-flow obligation floor.")
    return report
