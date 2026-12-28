"""Reproducible default-outcome simulation for software demonstration, never real lending validation."""
import json
import math
from datetime import datetime,timedelta,timezone
from pathlib import Path
import numpy as np
import pandas as pd
from pipeline.train_real import train_run,evaluate_run
from pipeline.release_pd import build_release

# Synthetic demo artifacts only: the hosted demo can stay awake for weeks without rebuilding them.
# Lender releases keep the 30-day default in pipeline.release_pd.
DEMO_VALIDITY=timedelta(days=365)


def product_rate():
    """The borrower page's fixed product rate; training uses the same pricing it will score."""
    product=Path(__file__).resolve().parents[1]/"rules"/"applicant_product.json"
    return float(json.loads(product.read_text(encoding="utf-8"))["interest_rate_annual_pct"])


def generate(directory,*,rows_per_partition=2000,seed=731):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    fixed_rate=product_rate()
    rng=np.random.RandomState(seed);records=[]
    dates=["2016-01-01","2018-01-01","2020-01-01","2022-01-01"]
    for partition,start in enumerate(dates):
        for i in range(rows_per_partition):
            # Amounts follow the product's INR 10,000 steps (50,000 to 800,000 inclusive).
            income=float(rng.uniform(45000,180000));amount=float(round(rng.uniform(50000,800000)/10000)*10000)
            # Priced at the product's fixed rate; the draw is kept so every other value is unchanged.
            tenure=int(rng.choice([12,24,36,48,60]));rng.uniform(8,20);rate=fixed_rate
            # About one borrower in five has no existing EMIs.
            bureau=int(rng.randint(620,851));debt=float(max(0.0,rng.uniform(-.05,.2))*income)
            living=float(max(12000,rng.uniform(.15,.35)*income))
            monthly=rate/1200;emi=amount*monthly/-math.expm1(-tenure*math.log1p(monthly))
            foir=(debt+emi)/income*100
            latent=-3.0+(760-bureau)/40+.065*(foir-20)+.000025*(living-20000)+.015*(rate-12)
            latent+=float(rng.normal(0,.15))
            probability=1/(1+math.exp(-max(-30,min(30,latent))))
            target=int(rng.uniform()<probability)
            applied=pd.Timestamp(start,tz="UTC")+pd.Timedelta(days=i%89)
            booked=applied+pd.Timedelta(days=1)
            observed=booked+pd.DateOffset(months=12)+pd.Timedelta(days=2)
            records.append({"application_id":f"SYN-PD-{partition}-{i}","borrower_id":f"SYN-B-{partition}-{i}",
                "application_date":applied.isoformat(),"disbursement_date":booked.isoformat(),
                "feature_snapshot_at":(applied-pd.Timedelta(hours=1)).isoformat(),
                "performance_observed_until":observed.isoformat(),"label_available_at":observed.isoformat(),
                "booked":True,"loan_type":"personal","default_90dpd_12m":target,"bureau_score":bureau,
                "monthly_income_inr":income,"requested_amount_inr":amount,"tenure_months":tenure,
                "interest_rate_annual_pct":rate,"existing_monthly_obligations_inr":debt,
                "essential_monthly_expenses_inr":living,"foir_total_obligations_pct":foir,
                "gender":"Female" if rng.uniform()<.5 else "Male"})
    config={"dataset_id":f"SYNTHETIC-PD-DEMO-seed-{seed}","source_type":"synthetic_fixture","product":"personal",
        "data_as_of":"2024-05-01T00:00:00Z","outcome":{"description":"Simulated 90+ DPD within 12 calendar months; Bernoulli defaults, not historical approval labels."},
        "features":[{"name":name,"kind":"numeric","available_at":"feature_snapshot_at"} for name in
            ("bureau_score","monthly_income_inr","requested_amount_inr","tenure_months","interest_rate_annual_pct",
             "existing_monthly_obligations_inr","essential_monthly_expenses_inr","foir_total_obligations_pct")],
        "windows":{name:{"start":dates[i]+"T00:00:00Z","end":dates[i][:4]+"-04-01T00:00:00Z"}
            for i,name in enumerate(("train","calibration","validation","test"))},
        "candidate":"logistic_regression","calibration":"sigmoid","random_seed":seed,
        "lending":{"max_bad_rate":.10,"selection_bad_rate_buffer":.025,"min_approved":100,"min_approval_rate":.15},
        "min_partition_rows":100,"min_class_rows":20,"audit_segments":["gender"],"min_segment_rows":50,"bootstrap_samples":20}
    data=directory/"simulated-defaults.csv";profile=directory/"training.json"
    pd.DataFrame(records).to_csv(data,index=False);profile.write_text(json.dumps(config,indent=2),encoding="utf-8")
    return data,profile


def build_demo_release(directory,*,registry=None):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    data,config=generate(directory/"input")
    run=directory/"run";train_run(data,config,run);report=evaluate_run(data,run)
    release,checksum=build_release(run,reviewed_by="synthetic-demo-bootstrap",evidence_ref="urn:synthetic-pd-demo:validation",
        justification="Software demonstration using simulated defaults and an untouched synthetic out-of-time test; no real lending claim.",root=registry,
        valid_until=datetime.now(timezone.utc)+DEMO_VALIDITY)
    return release,checksum,data,report
