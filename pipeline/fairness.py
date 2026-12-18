"""Subgroup lending diagnostics for the already locked default-risk backtest."""
import pandas as pd
from monitoring.metrics import subgroup_metrics


def fairness_report(frame,probabilities,*,threshold,segments,minimum_group,exposure_column,outcome_column):
    rows=[]
    for position,(_,row) in enumerate(frame.iterrows()):
        probability=float(probabilities[position])
        recommendation=None if threshold is None else probability<=threshold
        rows.append({"groups":{name:"UNKNOWN" if pd.isna(row[name]) else str(row[name]) for name in segments},
            "probability":probability,"score_semantics":"DEFAULT_PROBABILITY","recommendation":recommendation,
            "decision":"REVIEW_REQUIRED" if recommendation is None else "APPROVED" if recommendation else "REJECTED",
            "exposure_inr":float(row[exposure_column]),"defaulted":int(row[outcome_column])})
    return {"population":"HISTORICALLY_BOOKED_FULLY_OBSERVED_LOANS","threshold_locked_before_test":True,
        "groups":subgroup_metrics(rows,segments,minimum_group,minimum_group),
        "limitations":["This retrospective selection simulation cannot estimate rejected borrowers' outcomes.",
            "Small cells and insufficient default/nondefault denominators are suppressed.",
            "Descriptive disparities and confidence intervals do not establish legal fairness or causality."]}
