"""A hosted demo that stays awake must keep auto-approving, not drift into manual review.

Several independent time limits can cause that (baseline expiry, release expiry, monitoring
report age), so this moves the whole application's clock instead of checking each setting.
The demo reconfigures process-wide state, so it runs in its own interpreter.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DAYS=(0,2,8,29)


def test_demo_still_auto_approves_after_weeks_awake():
    result=subprocess.run([sys.executable,"-m","tests.test_demo_uptime",*map(str,DAYS)],
        cwd=ROOT,capture_output=True,text=True,timeout=300)
    assert result.returncode==0,result.stderr[-3000:]
    outcomes=json.loads(result.stdout.strip().splitlines()[-1])
    assert outcomes=={str(day):"APPROVED" for day in DAYS}


def move_clock(days):
    """Shift now() in every loaded project module and in the database column defaults."""
    import datetime as dt
    from utils.db_utils import Base
    offset=dt.timedelta(days=days)

    class Clock(dt.datetime):
        @classmethod
        def now(cls,tz=None):return dt.datetime.now(tz)+offset
        @classmethod
        def utcnow(cls):return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)+offset

    class Day(dt.date):
        @classmethod
        def today(cls):return dt.date.today()+offset

    packages={"agents","api","demo","monitoring","pipeline","rules","serving","utils"}
    for name,module in list(sys.modules.items()):
        if name.split(".")[0] not in packages:continue
        for attribute,real,moved in (("datetime",dt.datetime,Clock),("date",dt.date,Day)):
            current=getattr(module,attribute,None)
            if isinstance(current,type) and issubclass(current,real):setattr(module,attribute,moved)
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if column.default is not None and column.default.is_callable and "DATETIME" in str(column.type).upper():
                column.default.arg=lambda context:Clock.utcnow()


async def probe(days):
    import httpx
    from demo.run import configure
    context=configure()
    from demo.catalog import EXTRA_SEEDS,seed_body
    from demo.server import SEEDS,create_app
    app=create_app(context);outcomes={}
    async with app.router.lifespan_context(app):
        seeds=(*SEEDS,*EXTRA_SEEDS)
        seed=next(s for s,done in zip(seeds,context["seeded_applicants"]) if done["status"]=="APPROVED")
        income,emis,expenses=seed["money"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver",timeout=60) as client:
            for index,day in enumerate(days):
                move_clock(day)
                link=await client.post("/api/v1/applicant/bank-link",json={"monthly_income_inr":income,
                    "existing_monthly_obligations_inr":emis,"essential_monthly_expenses_inr":expenses,"consent":True})
                link.raise_for_status()
                result=await client.post("/api/v1/applicant/applications",json=seed_body(seed,100+index,link.json()["link_id"]))
                result.raise_for_status()
                outcomes[str(day)]=result.json()["status"]["status"]
    from utils.db_utils import engine
    engine.dispose()
    return context["session"],outcomes


if __name__=="__main__":
    import asyncio
    import shutil
    session,outcomes=asyncio.run(probe([int(day) for day in sys.argv[1:]]))
    shutil.rmtree(session,ignore_errors=True)  # only the session this process created
    print(json.dumps(outcomes))
