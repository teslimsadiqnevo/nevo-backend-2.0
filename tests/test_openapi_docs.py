import types

from fastapi.testclient import TestClient

from nevo.main import app

OPS_KEY = "k" * 40
DOC_PATHS = ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")


def test_swagger_and_openapi_endpoints_are_wired() -> None:
    client = TestClient(app)
    assert client.get("/openapi.json").json()["info"]["title"] == "Nevo Backend API"
    swagger = client.get("/docs")
    assert swagger.status_code == 200 and "/openapi.json" in swagger.text
    assert client.get("/redoc").status_code == 200


def test_off_production_the_docs_stay_open(monkeypatch) -> None:
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    monkeypatch.setattr("nevo.main.docs_need_ops_key", lambda: False)
    client = TestClient(app)
    for path in DOC_PATHS:
        assert client.get(path).status_code == 200, path


def test_in_production_the_docs_ask_for_the_ops_key(monkeypatch) -> None:
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    monkeypatch.setattr("nevo.main.docs_need_ops_key", lambda: True)
    client = TestClient(app)
    for path in DOC_PATHS:
        asked = client.get(path)
        assert asked.status_code == 401, path
        assert asked.headers["WWW-Authenticate"].startswith("Basic"), path
        assert "paths" not in asked.text, path
        assert client.get(path, auth=("ops", "nope" * 10)).status_code == 401, path
        assert client.get(path, auth=("someone", OPS_KEY)).status_code == 401, path
        shown = client.get(path, auth=("ops", OPS_KEY))
        assert shown.status_code == 200, path
        assert shown.headers["Cache-Control"] == "no-store", path
    by_header = client.get("/openapi.json", headers={"X-Nevo-Ops-Key": OPS_KEY})
    assert by_header.status_code == 200 and "paths" in by_header.json()


def test_in_production_with_no_ops_key_set_the_docs_stay_shut(monkeypatch) -> None:
    # OpsSettings also reads .env, so a key set there would otherwise count.
    monkeypatch.setattr(
        "nevo.api.media_ops.OpsSettings",
        lambda: types.SimpleNamespace(report_key=None, api_shape_key=None),
    )
    monkeypatch.setattr("nevo.main.docs_need_ops_key", lambda: True)
    response = TestClient(app).get("/openapi.json", auth=("ops", ""))
    assert response.status_code == 503
    assert "paths" not in response.text


def test_the_ci_login_reads_the_api_shape_and_nothing_else(monkeypatch) -> None:
    ci_key = "c" * 40
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    monkeypatch.setenv("OPS_API_SHAPE_KEY", ci_key)
    monkeypatch.setattr("nevo.main.docs_need_ops_key", lambda: True)
    client = TestClient(app)

    shape = client.get("/openapi.json", auth=("ci", ci_key))
    assert shape.status_code == 200 and "paths" in shape.json()
    assert shape.headers["Cache-Control"] == "no-store"

    elsewhere = ("/docs", "/redoc", "/docs/oauth2-redirect", "/health/details")
    for path in (*elsewhere, "/api/ops/media-usage"):
        for user in ("ci", "ops"):
            assert client.get(path, auth=(user, ci_key)).status_code == 401, path
        by_header = client.get(path, headers={"X-Nevo-Ops-Key": ci_key})
        assert by_header.status_code == 401, path
    for login in (("ci", "nope" * 10), ("ci", OPS_KEY), ("ops", ci_key)):
        assert client.get("/openapi.json", auth=login).status_code == 401


def test_with_no_ci_key_set_the_ci_login_opens_nothing(monkeypatch) -> None:
    monkeypatch.setenv("OPS_REPORT_KEY", OPS_KEY)
    monkeypatch.setenv("OPS_API_SHAPE_KEY", "")
    monkeypatch.setattr("nevo.main.docs_need_ops_key", lambda: True)
    assert TestClient(app).get("/openapi.json", auth=("ci", "")).status_code == 401


def test_production_is_what_turns_the_check_on(monkeypatch) -> None:
    from nevo.core.config import get_settings
    from nevo.main import docs_need_ops_key

    for env, expected in (("production", True), ("development", False)):
        monkeypatch.setenv("APP_ENV", env)
        get_settings.cache_clear()
        try:
            assert docs_need_ops_key() is expected
        finally:
            get_settings.cache_clear()


def test_local_frontend_origin_can_preflight_api_requests() -> None:
    response = TestClient(app).options(
        "/api/v1/auth/login/password",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_openapi_schema_documents_existing_api_groups() -> None:
    schema = app.openapi()

    assert schema["info"]["title"] == "Nevo Backend API"
    assert schema["info"]["version"] == "2.0.0"
    tag_names = {tag["name"] for tag in schema["tags"]}
    assert {
        "authentication",
        "sso",
        "permissions",
        "admin",
        "billing",
        "consent",
        "teacher assignments",
        "signals",
        "content",
        "ai-gateway",
        "ask-nevo",
        "exports",
        "intelligence",
        "mastery",
        "scheduler",
        "system",
    }.issubset(tag_names)

    assert "/health" in schema["paths"]
    assert "/api/v1/auth/login/password" in schema["paths"]
    assert "/api/admin/adaptation-log" in schema["paths"]
    assert "/api/admin/compliance-audit" in schema["paths"]
    assert "/api/admin/compliance-audit/scan" in schema["paths"]
    assert "/api/admin/compliance-audit/report.pdf" in schema["paths"]
    assert "/api/billing/subscription" in schema["paths"]
    assert "/api/billing/invoices" in schema["paths"]
    assert "/api/billing/upcoming" in schema["paths"]
    assert "/api/billing/payment-method" in schema["paths"]
    assert "/api/billing/billing-contact" in schema["paths"]
    assert "/api/v1/ask-nevo/" in schema["paths"]
    assert "/api/v1/exports/iep" in schema["paths"]
    assert "/api/v1/auth/sso/{provider}/callback" in schema["paths"]
    assert "/api/signals/" in schema["paths"]
    assert "/api/content/parse" in schema["paths"]
    assert "/api/intelligence/adapt" in schema["paths"]
    assert "/api/mastery/update" in schema["paths"]
    assert "/api/mastery/student/{student_id}" in schema["paths"]
    assert "/api/mastery/class/{class_id}" in schema["paths"]
    assert "/api/mastery/school/{school_id}" in schema["paths"]
    assert "/api/scheduler/due-reviews/{student_id}" in schema["paths"]
    assert "/api/scheduler/record-review" in schema["paths"]
    assert "/api/intelligence/accommodations/{student_id}" in schema["paths"]
    assert "/api/intelligence/scaffolds/state/{student_id}/{concept_id}" in schema["paths"]
    assert "/api/intelligence/scaffolds/attempt" in schema["paths"]
    assert "/api/intelligence/scaffolds/history/{student_id}" in schema["paths"]
    assert schema["paths"]["/api/signals/"]["post"]["operationId"] == "signals_ingest_signal_batch"
