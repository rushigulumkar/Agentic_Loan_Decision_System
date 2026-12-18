"""Run tests without external credentials, services, or the application's audit DB."""
import os
import socket
import tempfile
import uuid
from pathlib import Path

import dotenv
import pytest

_patch = pytest.MonkeyPatch()
_database = Path(tempfile.gettempdir()) / f"loan-decisions-pytest-{uuid.uuid4().hex}.db"
for _key in list(os.environ):
    if any(part in _key for part in ("API_KEY", "DATABASE_URL", "CHROMA_CLOUD", "HF_TOKEN", "HUGGINGFACE", "CASHFLOW_PROVIDER_KEYS")):
        _patch.delenv(_key, raising=False)
_patch.setenv("SQLITE_PATH", str(_database))
_patch.setenv("ANONYMIZED_TELEMETRY", "False")
_patch.setenv("ENVIRONMENT", "development")
_patch.setenv("CORS_ORIGINS", "http://localhost:8501,http://localhost:3000")
_patch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
_connect = socket.socket.connect


def _offline_connect(sock, address):
    # Windows asyncio uses a loopback socket pair even for in-process TestClient.
    if isinstance(address, tuple) and address[0] in ("127.0.0.1", "localhost", "::1"):
        return _connect(sock, address)
    raise OSError("External network disabled during tests")


_patch.setattr(socket.socket, "connect", _offline_connect)


@pytest.fixture(scope="session", autouse=True)
def audit_database():
    from utils.db_utils import init_db
    init_db()
    yield
    from utils.db_utils import engine
    engine.dispose()
    _database.unlink(missing_ok=True)


def pytest_unconfigure(config):
    _patch.undo()


@pytest.fixture(autouse=True)
def test_principal():
    from api.app import app
    from api.auth import authenticated_principal, Principal
    app.dependency_overrides[authenticated_principal] = lambda: Principal("test-user", "test-tenant", ("integrator","reviewer","supervisor","auditor"))
    yield
    app.dependency_overrides.pop(authenticated_principal, None)
