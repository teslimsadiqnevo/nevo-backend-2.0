"""S179: a /me learner makes a lesson from pasted text or a photographed page."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.integration.test_me_identity import URL
from tests.integration.test_me_uploads import _signed_in, _upload

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]

PAGE = "Osmosis is the movement of water across a membrane, from weak to strong solution. "


class _Reader:
    def __init__(self, **answer):
        self.answer, self.requests = answer, []

    async def generate(self, request):
        self.requests.append(request)
        return SimpleNamespace(text=json.dumps(self.answer), fallback_used=False)


def _photo(client, auth, reader, body=None, kind="image/jpeg"):
    from nevo.api.ai_gateway import get_ai_gateway

    client.app.dependency_overrides[get_ai_gateway] = lambda: reader
    return client.post(
        "/api/v1/uploads/photo",
        params={"subject": "Biology"},
        headers={**auth, "Content-Type": kind},
        content=body if body is not None else b"\xff\xd8\xff" + uuid4().bytes,
    )


def test_pasted_text_becomes_a_lesson_and_counts_once(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    made = client.post(
        "/api/v1/uploads/text", headers=auth, json={"sourceText": f"{PAGE}{uuid4()}"}
    )
    assert made.status_code == 201, made.text
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 1


def test_a_photographed_page_becomes_a_lesson(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    reader = _Reader(person=False, readable=True, text=f"{PAGE}{uuid4()}")
    made = _photo(client, auth, reader)
    assert made.status_code == 201, made.text
    assert len(reader.requests) == 1
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 1


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"person": True, "readable": True, "text": PAGE}, "person_in_photo"),
        ({"person": False, "readable": False, "text": ""}, "photo_unreadable"),
    ],
)
def test_a_photo_nevo_cannot_use_costs_nothing(me, answer, code):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    refused = _photo(client, auth, _Reader(**answer))
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == code
    assert client.get("/api/v1/me/usage", headers=auth).json()["used"] == 0


def test_a_photo_is_not_read_once_the_allowance_is_spent(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    for _ in range(3):
        assert _upload(client, auth).status_code == 201
    reader = _Reader(person=False, readable=True, text=PAGE)
    refused = _photo(client, auth, reader)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "upload_allowance_exhausted"
    assert reader.requests == []


def test_only_photos_of_a_sensible_size_are_taken(me):
    client, mailer, _ = me
    _, auth = _signed_in(client, mailer)
    reader = _Reader(person=False, readable=True, text=PAGE)
    assert _photo(client, auth, reader, kind="application/pdf").status_code == 415
    assert _photo(client, auth, reader, body=b"\xff" * 4_000_000).status_code == 413
    assert _photo(client, auth, reader, body=b"").status_code == 422
    assert reader.requests == []
