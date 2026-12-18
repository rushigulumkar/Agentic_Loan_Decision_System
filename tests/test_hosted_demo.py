"""Public demo must be explicit, host-restricted and separated from live lending."""
import pytest
from demo.hosted import deployment_settings
from demo.smoke import exercise


def test_hosted_demo_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("LOAN_HOSTED_DEMO",raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME","loan-intelligence-demo.onrender.com")
    with pytest.raises(ValueError,match="explicitly"):
        deployment_settings()


@pytest.mark.parametrize("hostname",["","*","https://demo.onrender.com","demo.onrender.com/path","a..b","-a.onrender.com","a-.onrender.com"])
def test_hosted_demo_rejects_unsafe_hostnames(monkeypatch,hostname):
    monkeypatch.setenv("LOAN_HOSTED_DEMO","true")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME",hostname)
    with pytest.raises(ValueError,match="hostname|HOSTNAME"):
        deployment_settings()


def test_hosted_demo_uses_render_assigned_port_and_exact_host(monkeypatch):
    monkeypatch.setenv("LOAN_HOSTED_DEMO","true")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME","loan-intelligence-demo.onrender.com")
    monkeypatch.setenv("PORT","10000")
    assert deployment_settings()=={"hostname":"loan-intelligence-demo.onrender.com","port":10000}


@pytest.mark.parametrize("url,allowed",[("https://demo.onrender.com",False),("http://demo.onrender.com",True),
    ("https://production.example.com",True),("https://demo.onrender.com.evil.example",True)])
def test_smoke_cannot_mutate_arbitrary_remote_services(url,allowed):
    with pytest.raises(ValueError,match="loopback"):
        exercise(url,allow_hosted_demo=allowed)
