"""Photographs of signed consent forms go in a private bucket of their own."""

import asyncio
from uuid import uuid4

import pytest

from nevo.audio.config import AudioSettings
from nevo.consent import written
from nevo.storage.supabase import SupabaseStorage
from nevo.storage.wiring import build_consent_storage

BASE = {
    "SUPABASE_URL": "https://project.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "service-role-key",
    "SUPABASE_STORAGE_BUCKET": "lesson-media",
}


def _settings(**values) -> AudioSettings:
    return AudioSettings.model_validate({**BASE, **values})


def test_a_named_consent_bucket_is_used_and_kept_private():
    storage = build_consent_storage(
        _settings(SUPABASE_STORAGE_PUBLIC=True, CONSENT_STORAGE_BUCKET="consent-forms")
    )
    assert storage is not None and storage.configured
    assert storage._bucket == "consent-forms"
    assert storage.public is False


def test_forms_never_share_a_public_media_bucket():
    assert build_consent_storage(_settings(SUPABASE_STORAGE_PUBLIC=True)) is None


def test_with_no_consent_bucket_a_private_media_bucket_will_do():
    storage = build_consent_storage(_settings(SUPABASE_STORAGE_PUBLIC=False))
    assert storage is not None and storage._bucket == "lesson-media"
    assert storage.public is False


@pytest.fixture
def uploads(monkeypatch):
    seen: list[tuple[str, str]] = []

    async def upload(self, path, content, *, content_type):
        seen.append((self._bucket, path))

    monkeypatch.setattr(SupabaseStorage, "upload", upload)
    for name, value in BASE.items():
        monkeypatch.setenv(name, value)
    return seen


def _store() -> str | None:
    return asyncio.run(
        written.store_evidence(uuid4(), filename="form.jpg", content_type="image/jpeg", raw=b"x")
    )


def test_a_form_is_stored_in_the_consent_bucket(monkeypatch, uploads):
    monkeypatch.setenv("SUPABASE_STORAGE_PUBLIC", "true")
    monkeypatch.setenv("CONSENT_STORAGE_BUCKET", "consent-forms")
    path = _store()
    assert path is not None and path.startswith("consent/written/")
    assert uploads == [("consent-forms", path)]


def test_with_only_a_public_bucket_the_form_is_not_stored(monkeypatch, uploads):
    monkeypatch.setenv("SUPABASE_STORAGE_PUBLIC", "true")
    monkeypatch.delenv("CONSENT_STORAGE_BUCKET", raising=False)
    assert _store() is None
    assert uploads == []
