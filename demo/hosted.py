"""Explicitly enabled, synthetic-only Render investor demonstration.

Run one worker with ``python -m demo.hosted``; the live lending app stays separate.
"""
import os
import re


def deployment_settings():
    if os.getenv("LOAN_HOSTED_DEMO")!="true":
        raise ValueError("Set LOAN_HOSTED_DEMO=true to explicitly enable the public synthetic demo")
    hostname=os.environ.get("RENDER_EXTERNAL_HOSTNAME","").lower()
    if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?",hostname)
        or ".." in hostname or any(not part or part.startswith("-") or part.endswith("-") for part in hostname.split("."))):
        raise ValueError("A valid RENDER_EXTERNAL_HOSTNAME is required; URLs, paths and wildcards are forbidden")
    port=int(os.environ.get("PORT","10000"))
    if not 1024<=port<=65535:raise ValueError("PORT must be between 1024 and 65535")
    return {"hostname":hostname,"port":port}


def main():
    settings=deployment_settings()
    # Render hosts the API only; the two browser pages are deployed to Vercel.
    os.environ.setdefault("SERVE_FRONTEND", "false")
    # Bound BLAS worker counts before importing numpy/sklearn on small instances.
    for name in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS"):
        os.environ[name]="1"
    from demo.run import configure
    print("Loan Intelligence: preparing isolated synthetic model and evidence.",flush=True)
    context=configure(hosted=True)
    from demo.server import create_app
    import uvicorn
    print("Loan Intelligence: hosted synthetic API; session resets on restart.",flush=True)
    uvicorn.run(create_app(context),host="0.0.0.0",port=settings["port"],workers=1,log_level="info")


if __name__=="__main__":main()
