"""The provider page's list: every company that helps run Nevo, and where.

Public, because the cross-border consent points a parent to it before they
have agreed to anything (Lydia, 26 Dec). It is the school admin list itself,
so the two can never say different things.
"""

from fastapi import APIRouter

from nevo.api.admin import SubprocessorRegisterResponse, provider_register

router = APIRouter(prefix="/api/v1", tags=["system"])


@router.get("/providers", response_model=SubprocessorRegisterResponse)
async def providers() -> SubprocessorRegisterResponse:
    """Needs no sign-in. The same rows as /api/admin/compliance/subprocessors."""

    return provider_register()
