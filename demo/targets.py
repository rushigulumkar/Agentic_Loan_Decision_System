"""Restrict mutating smoke checks to identified synthetic demo origins."""
from urllib.parse import urlparse

VERCEL_DEMO_HOST = "loan-intelligence-xi.vercel.app"


def validate_target(url, *, allow_hosted_demo=False):
    parsed = urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError("Use a loopback or explicitly allowed hosted demo origin without credentials or a path")
    local = parsed.hostname in {"localhost", "127.0.0.1"} and parsed.scheme == "http"
    hosted = (allow_hosted_demo and parsed.scheme == "https" and parsed.port in (None, 443)
              and parsed.hostname is not None
              and (parsed.hostname.endswith(".onrender.com") or parsed.hostname == VERCEL_DEMO_HOST))
    if not local and not hosted:
        raise ValueError("Use loopback, or explicitly allow the hosted HTTPS Render or Loan Intelligence Vercel synthetic demo")
    return parsed, local
