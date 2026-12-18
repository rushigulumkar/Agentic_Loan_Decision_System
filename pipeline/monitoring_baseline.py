"""Build a fixed aggregate reference from an explicitly scored historical CSV.

python -m pipeline.monitoring_baseline --help
The command does not fit models, choose thresholds, or activate the artifact.
"""
import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime
import pandas as pd
from monitoring.contracts import MonitorPolicy
from monitoring.metrics import build_baseline


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("data","policy","output","version","product","model-version","preprocessing-version","source-ref",
                 "reference-start","reference-end","valid-until","score-semantics"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--probability-column",default="probability")
    parser.add_argument("--outcome-definition",help="JSON file declaring the PD outcome (required for DEFAULT_PROBABILITY)")
    args=parser.parse_args(argv)
    path=Path(args.data);before=hashlib.sha256(path.read_bytes()).hexdigest()
    policy=MonitorPolicy.model_validate_json(Path(args.policy).read_text(encoding="utf-8"))
    frame=pd.read_csv(path)
    required=[*policy.numeric_features,*policy.categorical_features,args.probability_column]
    if not set(required).issubset(frame.columns):raise ValueError("Missing reference feature/score columns")
    rows=[{"features":{name:None if pd.isna(row[name]) else row[name] for name in required if name!=args.probability_column},
           "probability":row[args.probability_column]} for _,row in frame.iterrows()]
    if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError("Reference CSV changed while reading")
    target=None
    if args.score_semantics=="DEFAULT_PROBABILITY":
        if not args.outcome_definition:raise ValueError("PD monitoring requires the model's exact outcome-definition JSON")
        target=json.loads(Path(args.outcome_definition).read_text(encoding="utf-8"))
    artifact=build_baseline(rows,policy,outcome_definition=target,version=args.version,product=args.product,model_version=args.model_version,
        preprocessing_version=args.preprocessing_version,score_semantics=args.score_semantics,source_ref=args.source_ref,
        data_sha256=before,reference_start=datetime.fromisoformat(args.reference_start.replace("Z","+00:00")),
        reference_end=datetime.fromisoformat(args.reference_end.replace("Z","+00:00")),
        valid_until=datetime.fromisoformat(args.valid_until.replace("Z","+00:00")))
    with Path(args.output).open("x",encoding="utf-8") as out:
        json.dump({"baseline":artifact.model_dump(mode="json"),"policy":policy.model_dump(mode="json"),
            "deployment_status":"STAGED_NOT_ACTIVATED"},out,indent=2,allow_nan=False)


if __name__=="__main__":main()
