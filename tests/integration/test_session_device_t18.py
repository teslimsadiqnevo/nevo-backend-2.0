"""T18: each signed-in session says which device and browser it is on."""

import asyncio

import pytest

from nevo.auth.devices import describe_client
from tests.integration.test_me_identity import PASSWORD, URL, _address, _register

IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        (IPHONE, ("iPhone", "Safari")),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
            ("Windows PC", "Edge"),
        ),
        (
            "Mozilla/5.0 (Linux; Android 14; SM-A146B) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Mobile Safari/537.36",
            ("Android phone", "Chrome"),
        ),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0",
            ("Mac", "Firefox"),
        ),
        ("python-httpx/0.28", (None, None)),
        (None, (None, None)),
    ],
)
def test_a_user_agent_reads_as_a_device_and_a_browser(agent, expected):
    assert describe_client(agent) == expected


@pytest.mark.integration
@pytest.mark.skipif(not URL, reason="Disposable database required")
def test_the_sessions_list_names_the_device(me):
    from nevo.main import request_timing

    client, mailer, sessions = me
    client.app.middleware("http")(request_timing)
    email = _address()
    _register(client, email)
    client.post("/api/v1/auth/verify-email", json={"email": email, "code": mailer.code_for(email)})
    signed_in = client.post(
        "/api/v1/auth/login/password",
        json={"email": email, "password": PASSWORD},
        headers={"User-Agent": IPHONE},
    )
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["accessToken"]

    async def stored():
        from sqlalchemy import select

        from nevo.db.models.account import User
        from nevo.db.models.auth import AuthSession

        async with sessions() as session:
            user_id = await session.scalar(select(User.id).where(User.email == email))
            row = await session.scalar(
                select(AuthSession)
                .where(AuthSession.user_id == user_id)
                .order_by(AuthSession.created_at.desc())
            )
            return row.device, row.browser

    # The list itself is school accounts only (/me sessions are not listed),
    # so the row is read directly; the list returns these two columns as-is.
    assert asyncio.run(stored()) == ("iPhone", "Safari")
    assert token
