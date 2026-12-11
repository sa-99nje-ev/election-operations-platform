import base64
import hashlib
import importlib
import os
import secrets

import pytest
from flask import Flask
from dashboard.access import install_dashboard_access


def auth_header(token, user="eop-admin"):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()}


@pytest.fixture
def protected():
    token = secrets.token_urlsafe(32)
    app = Flask(__name__)
    install_dashboard_access(app, hashlib.sha256(token.encode()).hexdigest())
    app.add_url_rule("/", "index", lambda: "protected")
    app.add_url_rule("/_dash-update-component", "callback", lambda: "protected", methods=["POST"])
    return app.test_client(), token


@pytest.mark.parametrize("path,method", [("/", "GET"), ("/_dash-layout", "GET"),
                                        ("/_dash-dependencies", "GET"), ("/_dash-update-component", "POST")])
def test_dashboard_anonymous_routes_denied(protected, path, method):
    client, _ = protected
    result = client.open(path, method=method)
    assert result.status_code == 401
    assert result.headers["Cache-Control"] == "no-store"


def test_dashboard_only_configured_admin_accepted(protected):
    client, token = protected
    assert client.get("/", headers=auth_header(token)).status_code == 200
    assert client.get("/", headers=auth_header(token, "officer")).status_code == 401
    assert client.get("/", headers=auth_header("wrong")).status_code == 401


def test_dashboard_cross_origin_callback_rejected(protected):
    client, token = protected
    headers = {**auth_header(token), "Origin": "https://other.invalid"}
    assert client.post("/_dash-update-component", headers=headers).status_code == 403


def test_dashboard_health_only_is_public(protected):
    client, _ = protected
    assert client.get("/healthz").data == b"ok\n"
    assert client.post("/healthz").status_code == 401


def test_dashboard_missing_digest_fails_closed():
    with pytest.raises(RuntimeError, match="DASHBOARD_ADMIN_TOKEN_SHA256"):
        install_dashboard_access(Flask(__name__), "")


def test_actual_dash_routes_and_aggregate_view(monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("DASHBOARD_ADMIN_TOKEN_SHA256", hashlib.sha256(token.encode()).hexdigest())
    monkeypatch.setenv("DASHBOARD_DATABASE_URL", os.environ["TEST_POSTGRES_DASHBOARD_ROLE_URL"])
    module = importlib.import_module("dashboard.app")
    client = module.server.test_client()
    for path in ("/", "/_dash-layout", "/_dash-dependencies", "/page-3"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=auth_header(token)).status_code == 200
    assert client.post("/_dash-update-component", json={}).status_code == 401
    from dashboard.callbacks.voters import read_status_counts
    from dashboard.database import engine
    try:
        assert all(set(row) == {"status", "count"} for row in read_status_counts())
    finally:
        engine.dispose()
