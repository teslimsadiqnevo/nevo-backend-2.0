"""S118: a teacher's own Google Drive or OneDrive, listed with their own token.

The school's connection lists the school's files (one stored Google refresh
token; for Microsoft, the school's root drive). C27 promises a teacher their
own files, so a teacher connects their own account here and, once connected,
the cloud picker lists and imports with that teacher's token instead.

The consent screen returns to the sign-in callback the school's provider app
already has registered (/api/v1/auth/sso/{provider}/callback). A state that
starts with ``drive.`` is this flow's, so no new redirect address has to be
registered with Google or Microsoft.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import quote, urlencode
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.sso import TeacherCloudConnection
from nevo.domain.accounts.vocabulary import SsoProvider
from nevo.domain.sso.entities import SsoCloudFile, SsoCloudFileItem, SsoSchoolConfig

STATE_PREFIX = "drive."
STATE_LIFETIME = timedelta(minutes=15)

GOOGLE_SCOPES = "openid email https://www.googleapis.com/auth/drive.readonly"
MICROSOFT_SCOPES = "openid email offline_access User.Read Files.Read.All"


class DriveConnectError(LookupError):
    """A connection could not be made or used; the message is safe to show."""


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def is_drive_state(state: str) -> bool:
    return state.startswith(STATE_PREFIX)


def _secret(service: object, provider: SsoProvider) -> str:
    client = service._provider(provider)  # type: ignore[attr-defined]
    secret = getattr(client, "_client_secret", None)
    if not secret:
        raise DriveConnectError("This provider is not set up for file import yet")
    return str(secret)


def _cipher(service: object) -> Any:
    cipher = getattr(service, "_credential_cipher", None)
    if cipher is None:
        raise DriveConnectError("Cloud credential encryption is not configured")
    return cipher


async def start(
    session: AsyncSession,
    service: object,
    *,
    user_id: UUID,
    school_id: UUID | None,
    provider: SsoProvider,
) -> str:
    """Begin a connection and return the provider's consent address."""

    config: SsoSchoolConfig = await service._require_school_config(  # type: ignore[attr-defined]
        school_id, provider=provider
    )
    _secret(service, provider)
    state = f"{STATE_PREFIX}{secrets.token_urlsafe(32)}"
    row = await session.scalar(
        select(TeacherCloudConnection).where(
            TeacherCloudConnection.user_id == user_id,
            TeacherCloudConnection.provider == provider,
        )
    )
    if row is None:
        row = TeacherCloudConnection(user_id=user_id, school_id=school_id, provider=provider)
        session.add(row)
    row.state_digest = _digest(state)
    row.state_expires_at = datetime.now(UTC) + STATE_LIFETIME
    await session.commit()
    redirect_uri = service._redirect_uri(provider)  # type: ignore[attr-defined]
    if provider is SsoProvider.GOOGLE:
        query = urlencode(
            {
                "client_id": config.client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": GOOGLE_SCOPES,
                "state": state,
                "hd": config.hosted_domain or "",
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "true",
            }
        )
        return f"https://accounts.google.com/o/oauth2/v2/auth?{query}"
    tenant = config.tenant_id or "common"
    query = urlencode(
        {
            "client_id": config.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": MICROSOFT_SCOPES,
            "prompt": "select_account",
            "state": state,
        }
    )
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?{query}"


async def finish(
    session: AsyncSession,
    service: object,
    *,
    provider: SsoProvider,
    code: str,
    state: str,
) -> TeacherCloudConnection:
    """Exchange the code for the teacher's token and keep it, encrypted."""

    row = await session.scalar(
        select(TeacherCloudConnection).where(
            TeacherCloudConnection.state_digest == _digest(state),
            TeacherCloudConnection.provider == provider,
        )
    )
    now = datetime.now(UTC)
    if row is None or row.state_expires_at is None or row.state_expires_at < now:
        raise DriveConnectError("That connection link has expired. Start again from Nevo.")
    config: SsoSchoolConfig = await service._require_school_config(  # type: ignore[attr-defined]
        row.school_id, provider=provider
    )
    secret = _secret(service, provider)
    redirect_uri = service._redirect_uri(provider)  # type: ignore[attr-defined]
    async with httpx.AsyncClient(timeout=20) as client:
        if provider is SsoProvider.GOOGLE:
            token = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": config.client_id,
                    "client_secret": secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            _ok(token, "Google did not accept the connection")
            body = token.json()
            profile = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {body['access_token']}"},
            )
            email = profile.json().get("email") if profile.is_success else None
        else:
            tenant = config.tenant_id or "common"
            token = await client.post(
                f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                data={
                    "client_id": config.client_id,
                    "client_secret": secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": MICROSOFT_SCOPES,
                },
            )
            _ok(token, "Microsoft did not accept the connection")
            body = token.json()
            profile = await client.get(
                "https://graph.microsoft.com/v1.0/me",
                headers={"Authorization": f"Bearer {body['access_token']}"},
                params={"$select": "mail,userPrincipalName"},
            )
            details = profile.json() if profile.is_success else {}
            email = details.get("mail") or details.get("userPrincipalName")
    refresh = body.get("refresh_token")
    if not refresh:
        raise DriveConnectError("The provider did not allow offline access. Try again.")
    row.credential_ciphertext = _cipher(service).encrypt(str(refresh))
    row.account_email = str(email)[:255] if email else None
    row.connected_at = now
    row.state_digest = None
    row.state_expires_at = None
    await session.commit()
    return row


async def token_for(
    session: AsyncSession, service: object, *, user_id: UUID, provider: SsoProvider
) -> str | None:
    """The teacher's refresh token, decrypted, or None when not connected."""

    ciphertext = await session.scalar(
        select(TeacherCloudConnection.credential_ciphertext).where(
            TeacherCloudConnection.user_id == user_id,
            TeacherCloudConnection.provider == provider,
            TeacherCloudConnection.connected_at.is_not(None),
        )
    )
    if not ciphertext:
        return None
    return str(_cipher(service).decrypt(ciphertext))


async def _microsoft_access_token(
    client: httpx.AsyncClient, config: SsoSchoolConfig, secret: str, refresh: str
) -> str:
    tenant = config.tenant_id or "common"
    token = await client.post(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data={
            "client_id": config.client_id,
            "client_secret": secret,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
            "scope": MICROSOFT_SCOPES,
        },
    )
    _ok(token, "Your OneDrive connection needs renewing. Connect it again.")
    return str(token.json()["access_token"])


async def list_files(
    service: object,
    *,
    school_id: UUID | None,
    provider: SsoProvider,
    refresh: str,
    query: str | None,
    drive_id: str | None,
    limit: int,
) -> tuple[SsoCloudFileItem, ...]:
    config: SsoSchoolConfig = await service._require_school_config(  # type: ignore[attr-defined]
        school_id, provider=provider
    )
    if provider is SsoProvider.GOOGLE:
        # Google's own listing already refreshes from provider_credential;
        # given the teacher's token, it lists the teacher's files.
        client = service._provider(provider)  # type: ignore[attr-defined]
        return cast(
            "tuple[SsoCloudFileItem, ...]",
            await client.list_files(
                config=replace(config, provider_credential=refresh),
                query=query,
                drive_id=drive_id,
                limit=limit,
            ),
        )
    secret = _secret(service, provider)
    async with httpx.AsyncClient(timeout=30) as client:
        access = await _microsoft_access_token(client, config, secret, refresh)
        headers = {"Authorization": f"Bearer {access}"}
        root = f"drives/{drive_id}" if drive_id else "me/drive"
        if query:
            escaped = quote(query.replace("'", "''"), safe="")
            url = f"https://graph.microsoft.com/v1.0/{root}/root/search(q='{escaped}')"
        else:
            url = f"https://graph.microsoft.com/v1.0/{root}/root/children"
        response = await client.get(
            url,
            headers=headers,
            params={
                "$top": str(limit),
                "$select": "id,name,size,lastModifiedDateTime,file,parentReference",
            },
        )
        _ok(response, "Your OneDrive files could not be listed")
    from nevo.sso.providers import _optional_datetime, _optional_int

    return tuple(
        SsoCloudFileItem(
            file_id=str(item["id"]),
            name=str(item.get("name") or "Untitled file"),
            content_type=str((item.get("file") or {}).get("mimeType") or ""),
            drive_id=str((item.get("parentReference") or {}).get("driveId") or drive_id or ""),
            size_bytes=_optional_int(item.get("size")),
            modified_at=_optional_datetime(item.get("lastModifiedDateTime")),
        )
        for item in response.json().get("value", [])
        if isinstance(item, dict) and item.get("id") and item.get("file")
    )[:limit]


async def download_file(
    service: object,
    *,
    school_id: UUID | None,
    provider: SsoProvider,
    refresh: str,
    file_id: str,
    drive_id: str | None,
) -> SsoCloudFile:
    config: SsoSchoolConfig = await service._require_school_config(  # type: ignore[attr-defined]
        school_id, provider=provider
    )
    if provider is SsoProvider.GOOGLE:
        client = service._provider(provider)  # type: ignore[attr-defined]
        return cast(
            SsoCloudFile,
            await client.download_file(
                config=replace(config, provider_credential=refresh),
                file_id=file_id,
                drive_id=drive_id,
            ),
        )
    secret = _secret(service, provider)
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        access = await _microsoft_access_token(client, config, secret, refresh)
        headers = {"Authorization": f"Bearer {access}"}
        root = f"drives/{drive_id}" if drive_id else "me/drive"
        base = f"https://graph.microsoft.com/v1.0/{root}/items/{file_id}"
        metadata = await client.get(base, headers=headers)
        _ok(metadata, "That OneDrive file was not found")
        content = await client.get(f"{base}/content", headers=headers)
        _ok(content, "That OneDrive file could not be downloaded")
    body = metadata.json()
    return SsoCloudFile(
        filename=str(body.get("name") or f"onedrive-{file_id}"),
        content_type=str(body.get("file", {}).get("mimeType") or "application/octet-stream"),
        content=content.content,
    )


def _ok(response: httpx.Response, message: str) -> None:
    if response.is_success:
        return
    raise DriveConnectError(message)
