"""The provider page is public and is the school admin list itself (Lydia, 26 Dec)."""

from fastapi.testclient import TestClient

from nevo.api.admin import provider_register
from nevo.main import app


def test_anyone_can_read_the_provider_list() -> None:
    response = TestClient(app).get("/api/v1/providers")

    assert response.status_code == 200
    assert response.json() == provider_register().model_dump(mode="json", by_alias=True)
    assert response.json()["status"] == "confirmed"
    assert all(row["region"] for row in response.json()["subprocessors"])
