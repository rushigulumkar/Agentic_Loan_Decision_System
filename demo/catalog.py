"""Twenty fictional investor-demo applications; never used by the live lending app.

Every row is submitted through the normal borrower API. Labels describe inputs,
not promised outcomes: policy, model, consent and monitoring decide each result.
Money is (monthly income, existing EMIs, living expenses), in INR.
"""

EXTRA_SEEDS = (
    dict(full_name="Demo 01 Strong salaried borrower", scenario="Strong salaried income", money=(125000,9000,28000), loan=(350000,36), pan=(815,830,"DABPA"), bank=True),
    dict(full_name="Demo 02 No existing EMIs", scenario="Debt-free borrower", money=(95000,0,22000), loan=(220000,24), pan=(795,820,"DABPB"), bank=True),
    dict(full_name="Demo 03 Self-employed", scenario="Self-employed income", money=(130000,12000,32000), loan=(420000,48), pan=(780,810,"DABPC"), bank=True, employment_type="self_employed"),
    dict(full_name="Demo 04 Business owner", scenario="Business owner", money=(150000,15000,38000), loan=(500000,48), pan=(795,825,"DABPD"), bank=True, employment_type="business"),
    dict(full_name="Demo 05 Minimum loan", scenario="Minimum amount, short tenure", money=(60000,3000,15000), loan=(50000,12), pan=(795,815,"DABPE"), bank=True),
    dict(full_name="Demo 06 Long repayment", scenario="60-month repayment period", money=(115000,8000,29000), loan=(480000,60), pan=(805,825,"DABPF"), bank=True),
    dict(full_name="Demo 07 Short repayment", scenario="12-month repayment period", money=(140000,7000,31000), loan=(180000,12), pan=(800,825,"DABPG"), bank=True),
    dict(full_name="Demo 08 Maximum loan", scenario="Maximum product amount", money=(170000,15000,35000), loan=(800000,48), pan=(820,840,"DABPH"), bank=True),
    dict(full_name="Demo 09 Missing bank evidence", scenario="Borrower must connect bank", money=(88000,4000,20000), loan=(240000,36), pan=(795,820,"DABPI"), bank=False),
    dict(full_name="Demo 10 Income mismatch", scenario="Declared income exceeds bank evidence", money=(110000,6000,26000), loan=(260000,36), pan=(800,825,"DABPJ"), bank={"monthly_income_inr":80000,"existing_monthly_obligations_inr":6000,"essential_monthly_expenses_inr":26000}),
    dict(full_name="Demo 11 Undeclared debt", scenario="Bank evidence contains additional EMIs", money=(105000,0,24000), loan=(310000,48), pan=(800,825,"DABPK"), bank={"monthly_income_inr":105000,"existing_monthly_obligations_inr":18000,"essential_monthly_expenses_inr":24000}),
    dict(full_name="Demo 12 High EMI burden", scenario="Existing debt exceeds policy affordability", money=(100000,48000,23000), loan=(320000,36), pan=(800,825,"DABPL"), bank=True),
    dict(full_name="Demo 13 High living costs", scenario="Living expenses fail affordability stress", money=(100000,8000,62000), loan=(300000,36), pan=(800,825,"DABPM"), bank=True),
    dict(full_name="Demo 14 Income shock", scenario="Budget becomes unaffordable under income stress", money=(75000,6000,43000), loan=(270000,24), pan=(795,820,"DABPN"), bank=True),
    dict(full_name="Demo 15 Elevated default risk", scenario="Minimum score with a large short loan", money=(102000,10000,24000), loan=(610000,24), pan=(720,724,"DABPO"), bank=True),
    dict(full_name="Demo 16 Low credit score", scenario="Credit score below the policy minimum", money=(120000,5000,25000), loan=(280000,36), pan=(690,710,"DABPP"), bank=True),
    dict(full_name="Demo 17 Politically exposed", scenario="PEP declaration requires policy review", money=(110000,9000,27000), loan=(330000,36), pan=(805,830,"DABPQ"), bank=True, pep=True),
    dict(full_name="Demo 18 Aadhaar applicant", scenario="Alternative identity document", money=(95000,5000,23000), loan=(210000,24), pan=(795,820,"DABPR"), bank=True, id_type="AADHAAR"),
    dict(full_name="Demo 19 Senior applicant", scenario="Senior applicant age-policy check", money=(85000,7000,21000), loan=(190000,36), pan=(790,820,"DABPS"), bank=True, age_years=72),
    dict(full_name="Demo 20 Outside model range", scenario="Income outside the model reference", money=(310000,20000,65000), loan=(650000,60), pan=(805,830,"DABPT"), bank=True),
)


def seed_body(seed, index, bank_link_id=None):
    """One deterministic request key, but freshly generated synthetic identity evidence."""
    from demo.identity import demo_pan, demo_aadhaar
    income, emis, expenses = seed["money"]
    amount, tenure = seed["loan"]
    identity_type = seed.get("id_type", "PAN")
    return {
        "request_key": f"demo-seed-{index}", "full_name": seed["full_name"],
        "age_years": seed.get("age_years",35), "gender": seed.get("gender","Female" if index%2 else "Male"),
        "pin_code":"400001", "employment_type":seed.get("employment_type","salaried"),
        "id_type":identity_type,
        "id_number":demo_aadhaar(*seed["pan"][:2],index) if identity_type=="AADHAAR" else demo_pan(*seed["pan"]),
        "pep":seed.get("pep",False), "kfs_acknowledged":True,
        "monthly_income_inr":income, "existing_monthly_obligations_inr":emis,
        "essential_monthly_expenses_inr":expenses, "requested_amount_inr":amount,
        "tenure_months":tenure, "bank_link_id":bank_link_id,
    }
