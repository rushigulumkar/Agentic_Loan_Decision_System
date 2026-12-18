"""Consent-bound deterministic cash-flow assessment; no transaction data reaches an LLM."""
from __future__ import annotations
import hashlib
import hmac
import json
import math
import os
import statistics
from datetime import date,datetime,timezone
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
from rules.policy_evidence import EvidenceResult,validate_result


class EvidenceError(ValueError):
    def __init__(self,code,message):
        super().__init__(message)
        self.code=code


class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid",frozen=True,allow_inf_nan=False,str_strip_whitespace=True)


class Transaction(Strict):
    transaction_id:str=Field(min_length=1,max_length=128)
    account_ref:str=Field(min_length=1,max_length=128)
    posted_on:date
    direction:Literal["CREDIT","DEBIT"]
    amount_inr:float=Field(gt=0,le=1e9,strict=True)
    category:Literal["SALARY","BUSINESS_INCOME","DEBT_PAYMENT","ESSENTIAL","OTHER_EXPENSE","CASH_WITHDRAWAL","TRANSFER","REFUND","LOAN_PROCEEDS","OTHER_CREDIT"]
    counterparty_ref:str=Field(min_length=1,max_length=128)

    @model_validator(mode="after")
    def direction_matches(self):
        credit={"SALARY","BUSINESS_INCOME","REFUND","LOAN_PROCEEDS","OTHER_CREDIT"}
        if self.category!="TRANSFER" and (self.category in credit)!=(self.direction=="CREDIT"):
            raise ValueError("Transaction direction conflicts with category")
        return self


class Statement(Strict):
    provider_id:str=Field(min_length=1,max_length=128)
    provider_statement_id:str=Field(min_length=1,max_length=128)
    tenant_id:str=Field(min_length=1,max_length=128)
    subject_id:str=Field(min_length=1,max_length=128)
    consent_id:str=Field(min_length=1,max_length=128)
    account_refs:tuple[str,...]=Field(min_length=1,max_length=20)
    coverage_start:date
    coverage_end:date
    fetched_at:datetime
    currency:Literal["INR"]="INR"
    coverage_complete:bool
    transactions:tuple[Transaction,...]=Field(max_length=20000)

    @model_validator(mode="after")
    def consistent(self):
        if self.fetched_at.tzinfo is None:raise ValueError("Provider timestamps require timezone")
        if self.coverage_start>=self.coverage_end:raise ValueError("Coverage end is exclusive")
        if self.fetched_at.astimezone(timezone.utc).date()<self.coverage_end:
            raise ValueError("Statement coverage cannot extend beyond collection")
        if len(set(self.account_refs))!=len(self.account_refs):raise ValueError("Duplicate account references")
        if len({t.transaction_id for t in self.transactions})!=len(self.transactions):raise ValueError("Duplicate transactions")
        if any(t.account_ref not in self.account_refs or not self.coverage_start<=t.posted_on<self.coverage_end for t in self.transactions):
            raise ValueError("Transactions outside authorized accounts or coverage")
        return self


class Limits(Strict):
    version:str
    required_complete_months:int=Field(ge=3,le=12)
    maximum_statement_age_days:int=Field(ge=1,le=30)
    income_mismatch_tolerance_pct:float=Field(ge=0,le=25)
    obligation_mismatch_tolerance_inr:float=Field(ge=0)
    maximum_income_cv:float=Field(ge=0,le=1)
    living_expense_floor_inr:float=Field(ge=0)
    minimum_surplus_inr:float=Field(ge=0)
    maximum_foir_pct:float=Field(gt=0,le=100)
    income_shock_pct:float=Field(gt=0,lt=100)
    rate_shock_percentage_points:float=Field(gt=0,le=20)


class Stress(Strict):
    scenario:Literal["BASE","INCOME_SHOCK","RATE_SHOCK","COMBINED"]
    income_inr:float=Field(gt=0)
    emi_inr:float=Field(ge=0)
    disposable_after_emi_inr:float
    foir_pct:float=Field(ge=0)
    passes:bool


class MonthlySummary(Strict):
    month:str=Field(pattern=r"^\d{4}-\d{2}$")
    complete_month:bool=True
    recurring_income_inr:float|None=Field(default=None,ge=0)
    observed_expenses_inr:float=Field(ge=0)


class RecurringObligation(Strict):
    counterparty_ref:str
    observed_months:int=Field(ge=1,le=13)
    conservative_payment_inr:float=Field(gt=0)


class Assessment(Strict):
    status:Literal["PASS","REVIEW_REQUIRED"]
    reason_codes:tuple[str,...]
    reasons:tuple[str,...]
    consent_id:str|None=None
    consent_version:int|None=None
    evidence_id:str|None=None
    evidence_sha256:str|None=None
    assessed_at:datetime=Field(default_factory=lambda:datetime.now(timezone.utc))
    policy_evidence:EvidenceResult|None=None
    policy_limits:Limits|None=None
    monthly_income_inr:float|None=Field(default=None,ge=0)
    observed_income_floor_inr:float|None=Field(default=None,ge=0)
    monthly_obligations_inr:float|None=Field(default=None,ge=0)
    observed_obligations_inr:float|None=Field(default=None,ge=0)
    living_expenses_inr:float|None=Field(default=None,ge=0)
    income_cv:float|None=Field(default=None,ge=0)
    disposable_before_emi_inr:float|None=None
    monthly_summary:tuple[MonthlySummary,...]=()
    recurring_obligations:tuple[RecurringObligation,...]=()
    stress_tests:tuple[Stress,...]=()

    @model_validator(mode="after")
    def consistent(self):
        if len(self.reason_codes)!=len(self.reasons):raise ValueError("Reason codes and explanations must align")
        if self.status=="REVIEW_REQUIRED" and not self.reason_codes:raise ValueError("Review requires a reason")
        if self.status=="PASS":
            if self.reason_codes or self.monthly_income_inr is None or self.monthly_income_inr<=0 or self.monthly_obligations_inr is None or self.living_expenses_inr is None:
                raise ValueError("Passing assessment requires verified financial values")
            expected=self.monthly_income_inr-self.monthly_obligations_inr-self.living_expenses_inr
            if self.disposable_before_emi_inr is None or not math.isclose(expected,self.disposable_before_emi_inr,abs_tol=.001):
                raise ValueError("Disposable income differs from financial values")
        return self


def provider_signature(statement,secret):
    return payload_signature(statement.model_dump(mode="json"),secret)


def payload_signature(value,secret):
    payload=json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
    return hmac.new(secret.encode(),payload,hashlib.sha256).hexdigest()


def verify_signature(statement,signature):
    verify_payload(statement.provider_id,statement.model_dump(mode="json"),signature)


def verify_payload(provider_id,payload,signature):
    keys=json.loads(os.environ.get("CASHFLOW_PROVIDER_KEYS","{}"))
    if not isinstance(keys,dict):raise ValueError("Invalid provider configuration")
    secret=keys.get(provider_id)
    if not isinstance(secret,str) or len(secret)<32 or not hmac.compare_digest(payload_signature(payload,secret),signature):
        raise ValueError("Untrusted provider or invalid statement signature")


def month_start_shift(value,offset):
    number=value.year*12+value.month-1+offset
    return date(number//12,number%12+1,1)


def analyze(statement,application,limits,*,now=None):
    now=now or datetime.now(timezone.utc)
    today=now.date()
    codes=[];reasons=[]
    def issue(code,message):codes.append(code);reasons.append(message)
    end=month_start_shift(today,0)
    start=month_start_shift(today,-limits.required_complete_months)
    months=[month_start_shift(start,i).strftime("%Y-%m") for i in range(limits.required_complete_months)]
    if not statement.coverage_complete or statement.coverage_start>start or statement.coverage_end<end:
        return Assessment(status="REVIEW_REQUIRED",reason_codes=("INSUFFICIENT_CASHFLOW_COVERAGE",),reasons=("Complete recent monthly statements are required.",))
    if (statement.fetched_at>now or (now-statement.fetched_at).total_seconds()>limits.maximum_statement_age_days*86400
            or statement.coverage_end>today or (today-statement.coverage_end).days>limits.maximum_statement_age_days):
        return Assessment(status="REVIEW_REQUIRED",reason_codes=("STALE_OR_FUTURE_STATEMENT",),reasons=("A current provider statement is required.",))
    income_streams={};debt_streams={};expenses={m:0.0 for m in months}
    for transaction in statement.transactions:
        if transaction.posted_on>today:raise ValueError("Future transaction")
        month=transaction.posted_on.strftime("%Y-%m")
        if transaction.category in {"SALARY","BUSINESS_INCOME"} and month in months:
            values=income_streams.setdefault(transaction.counterparty_ref,{m:0.0 for m in months})
            values[month]+=transaction.amount_inr
        elif transaction.category=="DEBT_PAYMENT" and start<=transaction.posted_on:
            # New commitments in the current partial month are also retained.
            values=debt_streams.setdefault(transaction.counterparty_ref,{})
            values[month]=values.get(month,0)+transaction.amount_inr
        elif transaction.category in {"ESSENTIAL","OTHER_EXPENSE","CASH_WITHDRAWAL"} and start<=transaction.posted_on:
            expenses[month]=expenses.get(month,0)+transaction.amount_inr
    recurring=[values for values in income_streams.values() if all(values[m]>0 for m in months)]
    income=[sum(values[m] for values in recurring) for m in months]
    floor=min(income)
    mean=statistics.mean(income)
    cv=statistics.pstdev(income)/mean if mean else 0
    if not floor:issue("INCOME_NOT_VERIFIED","No recurring income stream covers every required month.")
    if cv>limits.maximum_income_cv:issue("VOLATILE_INCOME","Recurring income varies beyond the reviewed lender limit.")
    declared=application.get("monthly_income_inr")
    if declared is not None and (not isinstance(declared,(int,float)) or not math.isfinite(declared) or declared<=0):
        raise ValueError("Invalid declared income")
    if declared and declared>floor*(1+limits.income_mismatch_tolerance_pct/100):
        issue("INCOME_MISMATCH","Declared income exceeds the conservative recurring-credit evidence.")
    effective_income=min(declared,floor) if declared is not None else floor
    debts=[{"counterparty_ref":key,"observed_months":len(values),"conservative_payment_inr":max(values.values())} for key,values in sorted(debt_streams.items())]
    debt_floor=sum(d["conservative_payment_inr"] for d in debts)
    obligations=application.get("existing_monthly_obligations_inr")
    if obligations is None:issue("OBLIGATION_DECLARATION_REQUIRED","Declare all monthly obligations, including off-account debts.")
    elif not isinstance(obligations,(int,float)) or not math.isfinite(obligations) or obligations<0:raise ValueError("Invalid declared obligations")
    elif obligations+limits.obligation_mismatch_tolerance_inr<debt_floor:
        issue("OBLIGATION_MISMATCH","Statements show debt payments above the declared monthly obligations.")
    effective_debt=max(obligations or 0,debt_floor)
    living=application.get("essential_monthly_expenses_inr")
    if living is None:issue("EXPENSE_DECLARATION_REQUIRED","Declare essential monthly living expenses, including off-account/cash expenses.")
    elif isinstance(living,bool) or not isinstance(living,(int,float)) or not math.isfinite(living) or living<0:raise ValueError("Invalid expense declaration")
    effective_living=max(living or 0,max(expenses.values()),limits.living_expense_floor_inr)
    return Assessment(status="REVIEW_REQUIRED" if codes else "PASS",reason_codes=tuple(codes),reasons=tuple(reasons),
        monthly_income_inr=effective_income,observed_income_floor_inr=floor,monthly_obligations_inr=effective_debt,
        observed_obligations_inr=debt_floor,living_expenses_inr=effective_living,income_cv=cv,
        disposable_before_emi_inr=effective_income-effective_debt-effective_living,
        monthly_summary=tuple({"month":m,"recurring_income_inr":income[i],"observed_expenses_inr":expenses[m]} for i,m in enumerate(months))
            +tuple({"month":m,"complete_month":False,"recurring_income_inr":None,"observed_expenses_inr":value}
                for m,value in sorted(expenses.items()) if m not in months),
        recurring_obligations=tuple(debts))


def stress_test(assessment,application,limits):
    if assessment.status!="PASS":return assessment
    principal=application["requested_amount_inr"];months=application["tenure_months"];rate=application["interest_rate_annual_pct"]
    scenarios=[]
    for name,shock,bump in (("BASE",0,0),("INCOME_SHOCK",limits.income_shock_pct,0),
        ("RATE_SHOCK",0,limits.rate_shock_percentage_points),("COMBINED",limits.income_shock_pct,limits.rate_shock_percentage_points)):
        monthly=(rate+bump)/1200
        emi=principal/months if monthly==0 else principal*monthly/-math.expm1(-months*math.log1p(monthly))
        income=assessment.monthly_income_inr*(1-shock/100)
        surplus=income-assessment.monthly_obligations_inr-assessment.living_expenses_inr-emi
        foir=(assessment.monthly_obligations_inr+emi)/income*100
        scenarios.append(Stress(scenario=name,income_inr=income,emi_inr=emi,disposable_after_emi_inr=surplus,foir_pct=foir,
            passes=surplus>=limits.minimum_surplus_inr and foir<=limits.maximum_foir_pct))
    failed=[s.scenario for s in scenarios if not s.passes]
    return assessment.model_copy(update={"stress_tests":tuple(scenarios),
        "status":"REVIEW_REQUIRED" if failed else "PASS",
        "reason_codes":tuple("CASHFLOW_"+name+"_FAILED" for name in failed),
        "reasons":tuple(name+" affordability does not meet reviewed lender limits." for name in failed)})


def assess_cashflow(application):
    """Load live consent/provider evidence and attach aggregate-only provenance."""
    from utils.cashflow_store import load_evidence
    from agents.rag_agent import retrieve_feature_guidelines
    from agents.decision_engine import ROOT
    failure_code="CASHFLOW_POLICY_UNAVAILABLE"
    try:
        limits=Limits.model_validate_json((ROOT/"rules/cashflow_policy.json").read_text())
        failure_code="CASHFLOW_EVIDENCE_UNAVAILABLE"
        statement,consent,evidence_id,checksum=load_evidence(application)
        failure_code="CASHFLOW_POLICY_UNAVAILABLE"
        values={"CASHFLOW_LIMITS":limits.model_dump(mode="json")}
        raw=retrieve_feature_guidelines(application,rule_values=values)
        evidence=EvidenceResult.model_validate(raw["evidence_result"])
        validate_result(evidence,values)
        if raw.get("retrieval_status")!="complete" or evidence.context.product!=application["loan_type"] or any(b.source_type!="LENDER_POLICY" for b in evidence.bindings):raise ValueError("Unreviewed cash-flow limits")
        result=analyze(statement,application,limits).model_copy(update={"consent_id":consent.id,"consent_version":consent.version,
            "evidence_id":evidence_id,"evidence_sha256":checksum,"policy_evidence":evidence,"policy_limits":limits})
        return result,limits
    except EvidenceError as exc:
        return Assessment(status="REVIEW_REQUIRED",reason_codes=(exc.code,),reasons=(str(exc),)),None
    except (ValueError,KeyError,OSError,TypeError):
        return Assessment(status="REVIEW_REQUIRED",reason_codes=(failure_code,),
            reasons=("Current purpose-bound consent, authenticated statement evidence and reviewed cash-flow limits are required.",)),None
