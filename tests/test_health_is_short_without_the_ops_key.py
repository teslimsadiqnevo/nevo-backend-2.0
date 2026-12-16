"""/health tells anyone only that it is up and which build; the rest needs the ops key."""

import base64

from fastapi.testclient import TestClient

from nevo.main import PUBLIC_HEALTH, app

OPS_KEY = "k" * 40


def test_anyone_sees_status_commit_and_schema_only(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    client = TestClient(app)
    for headers in ({}, {"X-Nevo-Ops-Key": "nope" * 10}):
        response = client.get("/health", headers=headers)
        assert response.status_code == 200
        assert set(response.json()) == set(PUBLIC_HEALTH)
        assert response.headers["Cache-Control"] == "no-store"


def test_the_ops_key_shows_everything(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    client = TestClient(app)
    by_header = client.get("/health", headers={"X-Nevo-Ops-Key": OPS_KEY}).json()
    assert {"databaseHost", "payments", "paymentsMode", "lessonAudio"} <= set(by_header)
    basic = base64.b64encode(f"ops:{OPS_KEY}".encode()).decode()
    by_basic = client.get("/health", headers={"Authorization": f"Basic {basic}"}).json()
    assert set(by_basic) == set(by_header)


def test_with_no_ops_key_set_nobody_sees_the_detail(monkeypatch):
    monkeypatch.delenv("OPS_REPORT_KEY", raising=False)
    body = TestClient(app).get("/health", headers={"X-Nevo-Ops-Key": ""}).json()
    assert set(body) == set(PUBLIC_HEALTH)


def test_the_details_page_asks_a_browser_for_the_password(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    client = TestClient(app)
    asked = client.get("/health/details")
    assert asked.status_code == 401
    assert asked.headers["WWW-Authenticate"].startswith("Basic")
    wrong = client.get("/health/details", auth=("ops", "nope" * 10))
    assert wrong.status_code == 401
    shown = client.get("/health/details", auth=("ops", OPS_KEY))
    assert shown.status_code == 200 and "paymentsMode" in shown.json()
    assert shown.headers["Cache-Control"] == "no-store"
