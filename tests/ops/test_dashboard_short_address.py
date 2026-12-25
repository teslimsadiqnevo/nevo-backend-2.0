from fastapi.testclient import TestClient

from nevo.main import app

KEY = "test-ops-report-key-with-at-least-32-characters"


def test_the_short_address_opens_the_dashboard_and_its_login(monkeypatch):
    monkeypatch.setenv("OPS_REPORT_KEY", KEY)
    client = TestClient(app)

    redirect = client.get("/ops/dashboard", follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "/api/ops/media-usage/view/operations-overview"

    signed_out = client.get("/ops/dashboard")
    assert signed_out.status_code == 401
    assert signed_out.headers["www-authenticate"] == 'Basic realm="Nevo Ops"'
