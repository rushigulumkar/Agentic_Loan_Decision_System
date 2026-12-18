"""Pure, fixed-reference diagnostics. No threshold fitting on the current cohort."""
import math
from numbers import Real
from collections import defaultdict
from datetime import datetime, timezone
import numpy as np
from monitoring.contracts import Baseline, NumericReference, CategoryReference
from rules.policy_evidence import digest


def numeric(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def counts(values, cuts):
    clean = [float(v) for v in values if numeric(v)]
    return np.bincount(np.searchsorted(cuts, clean, side="right"), minlength=len(cuts)+1).tolist()


def psi(reference, current):
    a, b = (np.asarray(v, dtype=float)+0.5 for v in (reference, current))
    a, b = a/a.sum(), b/b.sum()
    return float(np.sum((b-a)*np.log(b/a)))


def js(reference, current):
    a, b = (np.asarray(v, dtype=float)+0.5 for v in (reference, current))
    a, b = a/a.sum(), b/b.sum(); middle=(a+b)/2
    return float((np.sum(a*np.log2(a/middle))+np.sum(b*np.log2(b/middle)))/2)


def wilson(success, total):
    if not total: return None
    z=1.959963984540054; p=success/total; denom=1+z*z/total
    mid=(p+z*z/(2*total))/denom
    half=z*math.sqrt(p*(1-p)/total+z*z/(4*total*total))/denom
    return {"lower":max(0,mid-half), "upper":min(1,mid+half)}


def build_baseline(rows, policy, **metadata):
    if len(rows)<policy.minimum_reference: raise ValueError("Insufficient reference observations")
    numeric_refs=[]; categorical_refs=[]
    for name in policy.numeric_features:
        values=[r.get("features",{}).get(name) for r in rows]
        clean=[float(v) for v in values if numeric(v)]
        if not clean: raise ValueError("Numeric reference feature is entirely missing: "+name)
        low, high=min(clean),max(clean)
        # Include explicit bounds so tails are visible even for constant references.
        cuts=tuple(sorted(set([low,*np.quantile(clean,np.linspace(.1,.9,9)).tolist(),float(np.nextafter(high,math.inf))])))
        numeric_refs.append(NumericReference(name=name,minimum=low,maximum=high,cuts=cuts,
            counts=counts(values,cuts),missing=len(values)-len(clean)))
    for name in policy.categorical_features:
        values=[r.get("features",{}).get(name) for r in rows]
        categories=tuple(sorted(set(str(v) for v in values if v is not None)))
        categorical_refs.append(CategoryReference(name=name,categories=categories,
            counts=tuple(sum(v is not None and str(v)==c for v in values) for c in categories),
            missing=sum(v is None for v in values)))
    probabilities=[r.get("probability") for r in rows]
    if any(not numeric(v) or not 0<=v<=1 for v in probabilities): raise ValueError("Reference scores must be finite probabilities")
    return Baseline(rows=len(rows), numeric=tuple(numeric_refs),categorical=tuple(categorical_refs),
        prediction_counts=counts(probabilities,np.arange(.1,1,.1)),**metadata)


def group_values(application):
    gender=str(application.get("gender") or "UNKNOWN")[:64]
    age=application.get("age_years")
    band="UNKNOWN" if not numeric(age) else ("18–29" if age<30 else "30–44" if age<45 else "45–59" if age<60 else "60+")
    return {"gender":gender,"age_band":band,"gender_age":gender+" / "+band}


def subgroup_metrics(rows, dimensions, minimum_group=30, minimum_outcomes=30):
    """All-application rates; threshold diagnostics use scored/matured denominators.

    Defaults are known only for observed booked loans. No rejected borrower labels
    are imputed and no approval-label probability is represented as P(default).
    """
    result={}
    for dimension in dimensions:
        partitions=defaultdict(list)
        for row in rows: partitions[str(row.get("groups",{}).get(dimension) or "UNKNOWN")].append(row)
        groups=[]
        for group, members in sorted(partitions.items()):
            n=len(members)
            if n<minimum_group:
                groups.append({"group":group,"status":"INSUFFICIENT_DATA","rows":n});continue
            approvals=sum(r.get("decision")=="APPROVED" for r in members)
            reviews=sum(r.get("decision")=="REVIEW_REQUIRED" for r in members)
            scored=[r for r in members if isinstance(r.get("recommendation"),bool)]
            mature=[r for r in scored if r.get("defaulted") in (0,1) and r.get("defaulted") is not None]
            good=[r for r in mature if r["defaulted"]==0];bad=[r for r in mature if r["defaulted"]==1]
            accepted=[r for r in mature if r["recommendation"]]
            defaults=sum(r["defaulted"] for r in accepted)
            amounts=sum(r.get("exposure_inr",0) for r in accepted)
            outcome_ready=len(mature)>=minimum_outcomes
            value={"group":group,"status":"MEASURED","rows":n,"approvals":approvals,"reviews":reviews,
                "approval_rate":approvals/n,"approval_interval":wilson(approvals,n),"review_rate":reviews/n,
                "scored_rows":len(scored),"model_recommendation_rate":sum(r["recommendation"] for r in scored)/len(scored) if scored else None,
                "matured_scored_rows":len(mature),"outcome_status":"MEASURED_BOOKED_ONLY" if outcome_ready else "INSUFFICIENT_OUTCOMES",
                "approved_bad_rate":defaults/len(accepted) if outcome_ready and len(accepted)>=minimum_outcomes else None,
                "good_capture_rate":sum(r["recommendation"] for r in good)/len(good) if len(good)>=minimum_outcomes else None,
                "false_approval_rate":sum(r["recommendation"] for r in bad)/len(bad) if len(bad)>=minimum_outcomes else None,
                "false_approvals_defaulted":sum(r["recommendation"] for r in bad) if len(bad)>=minimum_outcomes else None,
                "false_rejections_nondefaulted":sum(not r["recommendation"] for r in good) if len(good)>=minimum_outcomes else None,
                "approved_exposure_inr":sum(r.get("exposure_inr",0) for r in members if r.get("decision")=="APPROVED"),
                "amount_weighted_bad_rate":sum(r["defaulted"]*r.get("exposure_inr",0) for r in accepted)/amounts if outcome_ready and len(accepted)>=minimum_outcomes and amounts else None}
            pd_rows=[r for r in mature if r.get("score_semantics")=="DEFAULT_PROBABILITY"]
            value["brier_score"]=sum((r["probability"]-r["defaulted"])**2 for r in pd_rows)/len(pd_rows) if len(pd_rows)>=minimum_outcomes else None
            value["calibration_status"]="PD_LABELS_AVAILABLE" if value["brier_score"] is not None else "UNAVAILABLE_FOR_APPROVAL_LABEL_SCORES_OR_IMMATURE_OUTCOMES"
            groups.append(value)
        comparable=[g for g in groups if g["status"]=="MEASURED" and "UNKNOWN" not in g["group"]]
        rates=[g["approval_rate"] for g in comparable]
        model_rates=[g["model_recommendation_rate"] for g in comparable if g["model_recommendation_rate"] is not None and g["scored_rows"]>=minimum_group]
        ratio=min(rates)/max(rates) if len(rates)>=2 and max(rates)>0 else None
        result[dimension]={"groups":groups,"approval_ratio":ratio,
            "model_recommendation_ratio":min(model_rates)/max(model_rates) if len(model_rates)>=2 and max(model_rates)>0 else None,
            "model_recommendation_gap":max(model_rates)-min(model_rates) if len(model_rates)>=2 else None,
            "approval_gap":max(rates)-min(rates) if len(rates)>=2 else None,
            "status":"MEASURED" if len(comparable)>=2 else "INSUFFICIENT_COMPARABLE_GROUPS"}
    return result


def evaluate_window(rows, baseline, policy):
    findings=[];drift=[]
    def finding(code,metric,value,threshold,message,severity="BLOCKING"):
        findings.append(dict(code=code,metric=metric,value=value,threshold=threshold,message=message,severity=severity))
    ready=len(rows)>=policy.minimum_window
    scored=[r for r in rows if numeric(r.get("probability"))]
    drift_ready=len(scored)>=policy.minimum_window
    for ref in baseline.numeric:
        values=[r.get("features",{}).get(ref.name) for r in scored]
        missing=sum(not numeric(v) for v in values)
        score=psi([*ref.counts,ref.missing],[*counts(values,ref.cuts),missing]) if scored else None
        delta=abs(missing/len(scored)-ref.missing/baseline.rows) if scored else None
        drift.append({"feature":ref.name,"metric":"PSI","value":score,"missingness_delta":delta,"status":"MEASURED" if drift_ready else "INSUFFICIENT_DATA"})
        if drift_ready and score>=policy.psi_limit: finding("DATA_DRIFT",ref.name,score,policy.psi_limit,"Feature distribution differs from the approved reference.")
        if drift_ready and delta>=policy.missingness_delta_limit: finding("MISSINGNESS_DRIFT",ref.name,delta,policy.missingness_delta_limit,"Feature missingness changed materially.")
    for ref in baseline.categorical:
        values=[r.get("features",{}).get(ref.name) for r in scored]
        current=[sum(v is not None and str(v)==c for v in values) for c in ref.categories]
        unknown=sum(v is not None and str(v) not in ref.categories for v in values)
        missing=sum(v is None for v in values)
        score=js([*ref.counts,0,ref.missing],[*current,unknown,missing]) if scored else None
        delta=abs(missing/len(scored)-ref.missing/baseline.rows) if scored else None
        drift.append({"feature":ref.name,"metric":"JENSEN_SHANNON","value":score,"unknown_rows":unknown,"missingness_delta":delta,"status":"MEASURED" if drift_ready else "INSUFFICIENT_DATA"})
        if drift_ready and score>=policy.js_limit: finding("CATEGORY_DRIFT",ref.name,score,policy.js_limit,"Categorical distribution or unseen categories changed materially.")
        if drift_ready and delta>=policy.missingness_delta_limit: finding("MISSINGNESS_DRIFT",ref.name,delta,policy.missingness_delta_limit,"Categorical missingness changed materially.")
    prediction_psi=psi(baseline.prediction_counts,counts([r["probability"] for r in scored],np.arange(.1,1,.1))) if scored else None
    if len(scored)>=policy.minimum_window and prediction_psi>=policy.psi_limit:
        finding("PREDICTION_DRIFT","score_probability",prediction_psi,policy.psi_limit,"Score distribution differs from the version-matched reference.")
    fairness=subgroup_metrics(rows,policy.group_dimensions,policy.minimum_group,policy.minimum_outcomes)
    for dimension, result in fairness.items():
        if not ready or result["status"]!="MEASURED":continue
        if result["approval_ratio"] is not None and result["approval_ratio"]<policy.approval_ratio_floor and result["approval_gap"]>=policy.approval_gap_limit:
            finding("SUBGROUP_APPROVAL_DISPARITY",dimension,result["approval_ratio"],policy.approval_ratio_floor,"Subgroup selection disparity needs investigation; the entire model/product cohort is held.")
        if result["model_recommendation_ratio"] is not None and result["model_recommendation_ratio"]<policy.approval_ratio_floor and result["model_recommendation_gap"]>=policy.approval_gap_limit:
            finding("SUBGROUP_MODEL_DISPARITY",dimension+":model_recommendation",result["model_recommendation_ratio"],policy.approval_ratio_floor,
                "Pre-review model recommendation disparity persists independently of monitoring holds; investigate the whole model/product cohort.")
        groups=[g for g in result["groups"] if g["status"]=="MEASURED" and "UNKNOWN" not in g["group"]]
        for metric,limit in (("review_rate",policy.review_gap_limit),("good_capture_rate",policy.good_capture_gap_limit),("approved_bad_rate",policy.bad_rate_gap_limit)):
            values=[g[metric] for g in groups if g.get(metric) is not None]
            if len(values)>=2 and max(values)-min(values)>=limit:
                finding("SUBGROUP_"+metric.upper()+"_DISPARITY",dimension+":"+metric,max(values)-min(values),limit,"Subgroup lending metric differs materially; investigate labels, policy and model behavior.")
    if not ready: finding("INSUFFICIENT_MONITORING_DATA","window_rows",len(rows),policy.minimum_window,"Collect more observations; this window cannot establish stability or fairness.","INFO")
    return {"status":"CONCERN" if any(f["severity"]=="BLOCKING" for f in findings) else "MEASURED" if ready else "INSUFFICIENT_DATA",
        "rows":len(rows),"scored_rows":len(scored),"drift_status":"MEASURED" if drift_ready else "INSUFFICIENT_SCORED_DATA",
        "matured_outcomes":sum(r.get("defaulted") is not None for r in rows),
        "score_semantics":baseline.score_semantics,"drift":drift,"prediction_psi":prediction_psi,"fairness":fairness,"findings":findings,
        "limitations":["Disparity thresholds are investigation triggers, not legal findings or proof of fairness.",
            "Outcome metrics cover observed booked loans only; rejected/unmatured outcomes are not inferred.",
            "Approval-label probabilities are not default probabilities; calibration against repayment is unavailable for those scores."]}
