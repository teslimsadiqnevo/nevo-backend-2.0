"""S118: a teacher connects their own Drive, and the picker lists with it."""

import asyncio
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.integration.test_me_identity import URL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="Disposable database required"),
]


class _Cipher:
    def encrypt(self, value):
        return f"enc:{value}"

    def decrypt(self, value):
        return value.removeprefix("enc:")


class _Google:
    _client_secret = "secret"

    def __init__(self):
        self.listed_with = None

    async def list_files(self, *, config, query, drive_id, limit):
        self.listed_with = config.provider_credential
        return ()


class _Service:
    def __init__(self, school_id):
        from nevo.domain.accounts.vocabulary import SsoProvider
        from nevo.domain.sso.entities import SsoSchoolConfig

        self._credential_cipher = _Cipher()
        self.google = _Google()
        self.config = SsoSchoolConfig(
            school_id=school_id,
            school_url_slug="drv",
            provider=SsoProvider.GOOGLE,
            client_id="client",
            provider_credential="enc:school-token",
        )

    async def _require_school_config(self, school_id, *, provider):
        return self.config

    def _provider(self, provider):
        return self.google

    def _redirect_uri(self, provider):
        return "https://api.example/api/v1/auth/sso/google/callback"


def test_a_teachers_own_token_is_kept_and_used(me, monkeypatch):
    from nevo.db.models.account import School, User
    from nevo.domain.accounts.vocabulary import SsoProvider
    from nevo.sso import teacher_drive

    _, _, sessions = me

    async def seed():
        async with sessions.begin() as session:
            school = School(
                name="Drive",
                school_code=uuid.uuid4().hex[:10].upper(),
                school_url_slug=f"drv-{uuid.uuid4().hex[:8]}",
            )
            session.add(school)
            await session.flush()
            teacher = User(
                school_id=school.id,
                role="teacher",
                status="active",
                auth_method="email_password",
                first_name="Tolu",
                email=f"t-{uuid.uuid4().hex[:6]}@nevolearning-tests.com",
            )
            session.add(teacher)
            await session.flush()
            return school.id, teacher.id

    school_id, teacher_id = asyncio.run(seed())
    service = _Service(school_id)

    def provider(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "a", "refresh_token": "teacher-r"})
        return httpx.Response(200, json={"email": "tolu@school.example"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        teacher_drive.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(provider)),
    )

    async def run():
        async with sessions() as session:
            url = await teacher_drive.start(
                session,
                service,
                user_id=teacher_id,
                school_id=school_id,
                provider=SsoProvider.GOOGLE,
            )
        state = parse_qs(urlparse(url).query)["state"][0]
        assert teacher_drive.is_drive_state(state)
        async with sessions() as session:
            row = await teacher_drive.finish(
                session, service, provider=SsoProvider.GOOGLE, code="c", state=state
            )
            assert row.account_email == "tolu@school.example"
            assert row.credential_ciphertext == "enc:teacher-r"
        async with sessions() as session:
            # The state is one-time: used again, it is refused.
            with pytest.raises(teacher_drive.DriveConnectError):
                await teacher_drive.finish(
                    session, service, provider=SsoProvider.GOOGLE, code="c", state=state
                )
            own = await teacher_drive.token_for(
                session, service, user_id=teacher_id, provider=SsoProvider.GOOGLE
            )
        await teacher_drive.list_files(
            service,
            school_id=school_id,
            provider=SsoProvider.GOOGLE,
            refresh=own,
            query=None,
            drive_id=None,
            limit=10,
        )
        return own

    assert asyncio.run(run()) == "teacher-r"
    assert service.google.listed_with == "teacher-r"
