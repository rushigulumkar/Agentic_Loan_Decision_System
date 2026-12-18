"""The Render API can run without publishing the Vercel browser pages."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_frontend_hosting_is_independent_of_api(enabled):
    code = '''
import dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
from fastapi.testclient import TestClient
from api.app import app
client = TestClient(app)
enabled = __import__('os').environ['SERVE_FRONTEND'] == 'true'
for path in ('/apply/', '/manager/', '/assets/base.css'):
    response = client.get(path)
    assert response.status_code == (200 if enabled else 404), (path, response.status_code)
assert client.get('/console/', follow_redirects=False).status_code == (308 if enabled else 404)
root = client.get('/')
assert root.status_code == 200
assert ('borrower_page' in root.json()) == enabled
assert client.get('/api/v1/applicant/product').status_code == 200
'''
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "SERVE_FRONTEND": enabled, "ENVIRONMENT": "development",
             "APPLICANT_TENANT_ID": "frontend-routing-check"},
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_cpu_distribution_is_preserved_in_training_environment(monkeypatch):
    from pipeline import train_real

    def version(name):
        if name == "xgboost":
            raise train_real.importlib.metadata.PackageNotFoundError(name)
        return "3.2.0" if name == "xgboost-cpu" else "test-version"

    monkeypatch.setattr(train_real.importlib.metadata, "version", version)
    packages = train_real.environment()["packages"]
    assert packages["xgboost-cpu"] == "3.2.0"
    assert "xgboost" not in packages


def test_missing_xgboost_distribution_does_not_create_a_fake_environment(monkeypatch):
    from pipeline import train_real

    def version(name):
        if name in {"xgboost", "xgboost-cpu"}:
            raise train_real.importlib.metadata.PackageNotFoundError(name)
        return "test-version"

    monkeypatch.setattr(train_real.importlib.metadata, "version", version)
    with pytest.raises(train_real.importlib.metadata.PackageNotFoundError):
        train_real.environment()
