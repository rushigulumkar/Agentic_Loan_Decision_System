"""
api/app.py
==========
FastAPI Application — Production Entry Point

Startup sequence (runs once per container boot on Render):
  1. Initialise Neon.tech Postgres tables (idempotent CREATE IF NOT EXISTS)
  2. Verify Chroma vector-store connectivity
  3. Register routes, middleware, exception handlers

Calibrated PD releases are activated explicitly from PD_RELEASE_ROOT (docs/pd-serving.md).

Environment variables required for full cloud mode:
  GROQ_API_KEY             — primary LLM
  DATABASE_URL             — Neon.tech postgres connection string
  CHROMA_CLOUD_API_KEY     — Chroma Cloud API key
  CHROMA_CLOUD_TENANT      — Chroma Cloud tenant ID
  CORS_ORIGINS             — comma-separated allowed origins
"""

import os
import logging
from contextlib import asynccontextmanager
from typing import Dict, Any
from dotenv import load_dotenv

# Load local configuration once; never replace environment-provided credentials.
load_dotenv(override=False)

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

# ---------------------------------------------------------------------------
# Logging — configure before anything else so startup messages are visible
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO")),
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lifespan — runs at container start and shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Minimal startup — only initialise the Postgres tables.
    Everything else (HF model download, Chroma, LLM) is lazy-loaded on the
    first /evaluate request.  This keeps the 512 MB Render free-tier happy.
    """
    logger.info("🚀 Starting Loan Intelligence API (lazy-load mode)")

    # ── DB tables only — fast, no network except Neon TCP handshake ──────
    try:
        from utils.db_utils import init_db
        init_db()
        app.state.db_status = "healthy"
        logger.info("✅ Decision database tables initialised")
    except Exception as exc:
        app.state.db_status = f"error: {exc}"
        logger.error("❌ DB init failed: %s", exc)

    # Mark all heavy components as "pending" — loaded on first request
    app.state.model_health  = {"status": "pending", "note": "loaded on first request"}
    app.state.rag_health    = {"status": "pending", "note": "loaded on first request"}

    logger.info("✅ API ready (models will load on first /evaluate call)")
    yield

    logger.info("🛑 Shutting down Loan Intelligence API")


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def _parse_cors_origins() -> list:
    raw = os.getenv("CORS_ORIGINS", "http://localhost:8501,http://localhost:3000")
    return [o.strip() for o in raw.split(",") if o.strip()]

def _parse_allowed_hosts() -> list:
    raw = os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1")
    return [h.strip() for h in raw.split(",") if h.strip()]

IS_PRODUCTION = os.getenv("ENVIRONMENT", "development").lower() == "production"

app = FastAPI(
    title       = "Loan Intelligence API",
    description = (
        "Evidence-backed loan assessment with human review, "
        "fairness and drift monitoring, and explainable decisions.\n\n"
        "Backend: Render · DB: Neon Postgres · VectorDB: Chroma Cloud · "
        "LLM: Groq · Models: calibrated PD release registry"
    ),
    version     = "2.0.0",
    docs_url    = None if IS_PRODUCTION else "/docs",
    redoc_url   = None if IS_PRODUCTION else "/redoc",
    lifespan    = lifespan,
)

# ── CORS ────────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins     = _parse_cors_origins(),
    allow_credentials = True,
    allow_methods     = ["GET", "POST"],
    allow_headers     = ["*"],
)

# ── Trusted hosts (production only) ─────────────────────────────────────────
if IS_PRODUCTION:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=_parse_allowed_hosts(),
    )

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
from api.routes.evaluate import router as evaluate_router   # noqa: E402
app.include_router(evaluate_router, prefix="/api/v1", tags=["Loan Evaluation"])
from api.routes.reviews import router as review_router
app.include_router(review_router, prefix="/api/v1", tags=["Human Review"])
from api.routes.recourse import router as recourse_router
app.include_router(recourse_router, prefix="/api/v1", tags=["Borrower Recourse"])
from api.routes.cashflow import router as cashflow_router
app.include_router(cashflow_router, prefix="/api/v1", tags=["Consented Cash Flow"])
from api.routes.monitoring import router as monitoring_router
app.include_router(monitoring_router, prefix="/api/v1", tags=["Model Monitoring"])
from api.routes.models import router as models_router
app.include_router(models_router, prefix="/api/v1", tags=["Calibrated PD Models"])

from api.routes.applicant import router as applicant_router
app.include_router(applicant_router, prefix="/api/v1", tags=["Borrower Page"])
from api.routes.manager import router as manager_router
app.include_router(manager_router, prefix="/api/v1", tags=["Loan Manager Page"])

# Two pages: /apply/ for borrowers and /manager/ for the loan manager. Neither embeds
# credentials; the manager page needs an access key except in the synthetic demo.
from pathlib import Path
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
_frontend = Path(__file__).resolve().parents[1] / "frontend"
SERVE_FRONTEND = os.getenv("SERVE_FRONTEND", "true").lower() == "true"
if SERVE_FRONTEND:
    app.mount("/apply", StaticFiles(directory=_frontend / "apply", html=True), name="borrower-page")
    app.mount("/manager", StaticFiles(directory=_frontend / "manager", html=True), name="manager-page")
    app.mount("/assets", StaticFiles(directory=_frontend / "shared"), name="shared-assets")


@app.middleware("http")
async def revalidate_pages(request, call_next):
    """Browsers re-check page files on each load, so an update is never served stale."""
    response = await call_next(request)
    if request.url.path.startswith(("/apply", "/manager", "/assets")):
        response.headers["Cache-Control"] = "no-cache"
    return response


if SERVE_FRONTEND:
    @app.get("/console", include_in_schema=False)
    @app.get("/console/", include_in_schema=False)
    async def old_console():
        return RedirectResponse("/manager/", status_code=308)

# ---------------------------------------------------------------------------
# Health & status endpoints
# ---------------------------------------------------------------------------

@app.get("/", tags=["Meta"])
async def root():
    return {
        "service":       "Loan Intelligence API",
        "version":       "2.0.0",
        "environment":   os.getenv("ENVIRONMENT", "development"),
        "docs":          "/docs",
        "health":        "/health",
        **({"borrower_page": "/apply/", "manager_page": "/manager/"} if SERVE_FRONTEND else {}),
    }


@app.get("/health", tags=["Meta"])
async def health_check(request: Request) -> Dict[str, Any]:
    """Global component readiness for calibrated PD serving; tenant controls are checked per assessment.

    Legacy approval-model and explainer files cannot establish model readiness.
    Public health responses contain no tenant lending statistics.
    """

    # Health checks the active calibrated PD registry, never legacy approval artifacts.
    try:
        from utils.db_utils import SessionLocal
        from utils.review_models import PDDeployment
        from serving.service import read_release
        with SessionLocal() as model_db:
            scopes=model_db.query(PDDeployment).all()
            valid=0
            for scope in scopes:
                read_release(scope.release_id,expected_checksum=scope.release_sha256,
                    data_mode=getattr(request.app.state,"data_mode","LIVE"))
                valid+=1
        model_health={"status":"healthy" if valid else "degraded","score_semantics":"DEFAULT_PROBABILITY",
            "configured_scopes":valid,"note":"Individual tenants/products also require applicable policy and monitoring evidence."}
    except Exception:
        model_health={"status":"degraded","score_semantics":"DEFAULT_PROBABILITY",
            "note":"An active calibrated PD release is unavailable, invalid or expired."}

    # ── 2. Database ───────────────────────────────────────────────────────
    try:
        from utils.db_utils import SessionLocal
        from sqlalchemy import text
        with SessionLocal() as _db:
            _db.execute(text("SELECT 1"))
        db_health={"status":"healthy","backend":"postgresql" if os.getenv("DATABASE_URL","").startswith("postgresql") else "sqlite"}
    except Exception as exc:
        db_health = {"status": "error", "error": str(exc)}

    # ── 3. LLM — inspect configuration without a live call ─────────────────
    try:
        from utils.llm_utility import get_llm_provider, LLMProvider
        provider = get_llm_provider()
        llm_health = {
            "status":   "healthy",
            "provider": provider.value,
            "model":    os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
            "note":     "provider detected from env (no live ping on health check)",
        }
        # Only mark unhealthy if NO provider is configured at all
        if provider == LLMProvider.MOCK and not os.getenv("GROQ_API_KEY") and not os.getenv("OPENAI_API_KEY"):
            llm_health["status"] = "degraded"
            llm_health["note"]   = "No LLM API key configured — using MockLLM"
    except Exception as exc:
        llm_health = {"status": "error", "provider": "unknown", "error": str(exc)}

    if getattr(request.app.state,"data_mode","LIVE")=="SYNTHETIC_DEMO":
        llm_health={"status":"healthy","provider":"synthetic-policy-fixture","note":"Isolated demo adapter; no regulatory certification or external LLM is claimed."}

    # ── 4. Vector store — optional, degrades gracefully ──────────────────
    try:
        from agents.rag_agent import check_rag_health
        rag_health = check_rag_health()
    except Exception as exc:
        rag_health = {"status": "degraded", "error": str(exc)}

    # ── Aggregate ─────────────────────────────────────────────────────────
    components = {
        "models":       model_health,
        "database":     db_health,
        "llm":          llm_health,
        "vector_store": rag_health,   # optional — does NOT gate overall status
    }

    required_ok = all(
        components[c].get("status") == "healthy"
        for c in ("models", "database", "llm")
    )
    overall = "healthy" if required_ok else "degraded"

    # Identify what's broken for operator visibility
    issues = [
        f"{c}: {components[c].get('error', components[c].get('missing', components[c].get('detail', '')))}"
        for c in ("models", "database", "llm")
        if components[c].get("status") != "healthy"
    ]

    payload = {
        "status":      overall,
        "version":     "2.0.0",
        "environment": os.getenv("ENVIRONMENT", "development"),
        "evaluate_ready": required_ok,
        "components":  components,
        "issues":      issues if issues else None,
    }
    return JSONResponse(content=payload, status_code=200 if required_ok else 503)


@app.get("/status", tags=["Meta"])
async def detailed_status() -> Dict[str, Any]:
    """Deployment topology snapshot — useful for debugging."""
    return {
        "environment":       os.getenv("ENVIRONMENT", "development"),
        "llm_provider":      "groq" if os.getenv("GROQ_API_KEY") else "mock",
        "groq_model":        os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
        "database_backend":  "neon" if os.getenv("DATABASE_URL", "").startswith("postgresql") else "sqlite",
        "vector_db_backend": "cloud" if os.getenv("CHROMA_CLOUD_API_KEY") else "local",
        "cors_origins":      _parse_cors_origins(),
    }


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception on %s: %s", request.url, exc, exc_info=True)
    if not IS_PRODUCTION:
        return JSONResponse(
            status_code=500,
            content={"error": str(exc), "type": type(exc).__name__, "path": str(request.url)},
        )
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error"},
    )


# ---------------------------------------------------------------------------
# Dev entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    uvicorn.run(
        "api.app:app",
        host      = "0.0.0.0",
        port      = int(os.getenv("PORT", 8000)),
        reload    = not IS_PRODUCTION,
        log_level = os.getenv("LOG_LEVEL", "info").lower(),
    )
