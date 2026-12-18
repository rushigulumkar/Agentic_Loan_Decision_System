"""Realistic demo fixtures remain fictional and use valid borrower inputs."""
import pytest
from api.routes.applicant import Application
from api.portal import quote
from demo.catalog import EXTRA_SEEDS, seed_body
from demo.identity import synthetic_identity
from demo.targets import validate_target


def test_twenty_distinct_demo_applications_have_valid_pricing_and_identity():
    assert len(EXTRA_SEEDS)==20
    assert len({s["full_name"] for s in EXTRA_SEEDS})==20
    assert len({(*s["money"],*s["loan"]) for s in EXTRA_SEEDS})==20
    for index,seed in enumerate(EXTRA_SEEDS,4):
        body=Application.model_validate(seed_body(seed,index))
        quote(body.requested_amount_inr,body.tenure_months)
        identity=synthetic_identity(body.id_type,body.id_number)
        assert identity["ovd_provided"] and seed["pan"][0]<=identity["bureau_score"]<=seed["pan"][1]


@pytest.mark.parametrize("url",[
    "https://other.vercel.app","https://loan-intelligence-xi.vercel.app.evil.example",
    "https://user:password@loan-intelligence-xi.vercel.app","https://loan-intelligence-xi.vercel.app/path",
    "https://loan-intelligence-xi.vercel.app?target=other","http://loan-intelligence-xi.vercel.app",
])
def test_live_workflow_runner_refuses_unrelated_or_ambiguous_origins(url):
    with pytest.raises(ValueError):validate_target(url,allow_hosted_demo=True)


def test_vercel_mutations_require_explicit_opt_in():
    url="https://loan-intelligence-xi.vercel.app"
    with pytest.raises(ValueError):validate_target(url)
    assert validate_target(url,allow_hosted_demo=True)[1] is False
