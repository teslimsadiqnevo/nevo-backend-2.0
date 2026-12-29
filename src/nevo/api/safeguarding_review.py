"""The named reviewers' page: what is waiting, and what one child wrote.

Signed in by a code to a reviewer's own email, not the shared ops key, because
Lydia asked for every opening to be logged and a shared key cannot say who.
"""

from datetime import datetime
from html import escape
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Cookie,
    Depends,
    Form,
    HTTPException,
    Request,
    Response,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from nevo.api.dependencies import DatabaseSession
from nevo.db.models.safeguarding_record import (
    SafeguardingDevice,
    SafeguardingOpening,
    SafeguardingRecord,
    SafeguardingReviewer,
)
from nevo.notifications.branding import LOGO_ROUTE, render_email
from nevo.safety import reviewers
from nevo.safety.alerts import push_endpoint_allowed, push_public_key
from nevo.safety.records import RecordNotFound, SealedStorage, open_record, parent_was_told

PATH = "/safeguarding"
COOKIE = "nevo_safeguarding"
LAGOS = ZoneInfo("Africa/Lagos")
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; worker-src 'self'; manifest-src 'self'; "
        "connect-src 'self'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}
KINDS = {
    "harm": "Someone may be harming them",
    "self_harm": "They may hurt themselves",
    "distress": "Worried, after an earlier entry",
}
STYLE = """
body{margin:0;background:#f7f1e6;color:#2b2b2f;font:16px/1.6 -apple-system,'Segoe UI',Roboto,sans-serif}
main{max-width:640px;margin:0 auto;padding:28px 20px 60px}img{width:112px}h1{font-size:24px;color:#3b3f6e}
section,form.card{background:#fff;border:1px solid #ded7c8;border-radius:14px;padding:18px;margin:14px 0}
section p,section h2{margin:0 0 8px}h2{font-size:18px;color:#3b3f6e}.quiet{color:#6b6b73;font-size:14px}
.words{white-space:pre-wrap;overflow-wrap:anywhere;font-size:18px;border-left:3px solid #9a9ccb;padding-left:14px}
button{font:inherit;font-weight:600;background:#3b3f6e;color:#fff;border:0;border-radius:99px;padding:10px 22px}
input{font:inherit;width:100%;box-sizing:border-box;padding:10px;margin:6px 0 14px;border:1px solid #9a9ccb;border-radius:8px}
"""  # noqa: E501
SCRIPT = """
const button = document.getElementById('notify'), said = document.getElementById('notify-said');
button.addEventListener('click', async () => {
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
      said.textContent = 'On an iPhone, first use Share, then Add to Home Screen, and open it from there.';
      return;
    }
    if (await Notification.requestPermission() !== 'granted') {
      said.textContent = 'Notifications are turned off for this page in your phone settings.';
      return;
    }
    await navigator.serviceWorker.register('/safeguarding/worker.js', {scope: '/safeguarding'});
    const ready = await navigator.serviceWorker.ready;
    const raw = atob(button.dataset.key.replace(/-/g, '+').replace(/_/g, '/'));
    const subscription = await ready.pushManager.subscribe({
      userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, c => c.charCodeAt(0))});
    const answer = await fetch('/safeguarding/devices', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({endpoint: subscription.endpoint})});
    said.textContent = answer.ok ? 'Notifications are on for this device.' : 'That did not work. Please try again.';
  } catch (error) { said.textContent = 'That did not work. Please try again.'; }
});
"""  # noqa: E501
WORKER = """
self.addEventListener('push', event => event.waitUntil(self.registration.showNotification(
  'Nevo: please open this', {body: 'An entry is waiting for you to review.',
  tag: 'safeguarding', renotify: true, requireInteraction: true})));
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(clients.openWindow('/safeguarding'));
});
"""


def own_page_only(request: Request) -> None:
    """Refuse a script on another of our own sites, whose requests carry this
    cookie and which the API's CORS rules would let read the answer."""

    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, detail={"code": "safeguarding_other_site"})


router = APIRouter(prefix=PATH, include_in_schema=False, dependencies=[Depends(own_page_only)])
Token = Annotated[str | None, Cookie(alias=COOKIE)]


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta name='robots' content='noindex'><title>Nevo safeguarding</title>"
        f"<link rel='manifest' href='{PATH}/manifest.json'><style>{STYLE}</style></head>"
        f"<body><main><img src='{LOGO_ROUTE}' alt='Nevo'>{body}</main></body></html>",
        status_code=status,
        headers=HEADERS,
    )


def _when(moment: datetime) -> str:
    local = moment.astimezone(LAGOS)
    return f"{local.day} {local:%B %Y, %H:%M} Lagos"


def _sign_in_page(note: str = "") -> HTMLResponse:
    return _page(
        f"<h1>Sign in</h1><p>{escape(note)}</p>"
        f"<form class='card' method='post' action='{PATH}/code'><label>Your email"
        "<input type='email' name='email' autocomplete='email' required></label>"
        "<button>Send me a code</button></form>"
    )


def _code_page(email: str, note: str) -> HTMLResponse:
    return _page(
        f"<h1>Enter your code</h1><p>{escape(note)}</p>"
        f"<form class='card' method='post' action='{PATH}/sign-in'>"
        f"<input type='hidden' name='email' value='{escape(email, quote=True)}'>"
        "<label>Six-digit code<input name='code' inputmode='numeric' "
        "autocomplete='one-time-code' maxlength='6' required></label>"
        "<button>Sign in</button></form>"
    )


async def _reviewer(session: DatabaseSession, token: Token = None) -> SafeguardingReviewer:
    reviewer = await reviewers.signed_in(session, token)
    if reviewer is None:
        raise HTTPException(401, detail={"code": "safeguarding_sign_in_required"})
    return reviewer


Reviewer = Annotated[SafeguardingReviewer, Depends(_reviewer)]


def sealed_storage(request: Request) -> SealedStorage:
    return getattr(request.app.state, "sealed_storage", None) or SealedStorage()


@router.get("")
async def entries(session: DatabaseSession, token: Token = None) -> HTMLResponse:
    reviewer = await reviewers.signed_in(session, token)
    if reviewer is None:
        return _sign_in_page()
    records = list(
        await session.scalars(
            select(SafeguardingRecord)
            .order_by(
                SafeguardingRecord.opened_at.is_not(None), SafeguardingRecord.created_at.desc()
            )
            .limit(200)
        )
    )
    openings: dict[UUID, list[SafeguardingOpening]] = {}
    for opening in await session.scalars(
        select(SafeguardingOpening)
        .where(SafeguardingOpening.record_id.in_([record.id for record in records]))
        .order_by(SafeguardingOpening.opened_at)
    ):
        openings.setdefault(opening.record_id, []).append(opening)
    cards = "".join(
        f"<section><h2>{escape(KINDS.get(record.concern, 'For review'))}</h2>"
        f"<p>Written {_when(record.created_at)}</p>"
        + (
            "".join(
                f"<p class='quiet'>Opened by {escape(opening.reviewer_name)}, "
                f"{_when(opening.opened_at)}</p>"
                for opening in openings.get(record.id, [])
            )
            or "<p class='quiet'>Not opened yet</p>"
        )
        + f"<form method='post' action='{PATH}/{record.id}'><button>Open</button></form></section>"
        for record in records
    )
    return _page(
        f"<h1>Entries to review</h1><p>Signed in as {escape(reviewer.name)}. Every time an entry "
        "is opened, your name and the time are recorded.</p>"
        f"{cards or '<section><p>Nothing is waiting.</p></section>'}"
        "<section><h2>Notifications</h2><p>Turn them on for each phone or computer you use.</p>"
        f"<button id='notify' data-key='{push_public_key()}'>Turn on notifications</button>"
        "<p id='notify-said' role='status'></p></section>"
        f"<form method='post' action='{PATH}/sign-out'><button>Sign out</button></form>"
        f"<script src='{PATH}/page.js'></script>"
    )


@router.get("/page.js")
async def script() -> Response:
    return Response(SCRIPT, media_type="text/javascript", headers=HEADERS)


@router.get("/worker.js")
async def worker() -> Response:
    return Response(
        WORKER, media_type="text/javascript", headers=HEADERS | {"Service-Worker-Allowed": PATH}
    )


@router.get("/manifest.json")
async def manifest() -> dict[str, str]:
    return {
        "name": "Nevo safeguarding",
        "short_name": "Safeguarding",
        "start_url": PATH,
        "scope": PATH,
        "display": "standalone",
        "background_color": "#f7f1e6",
        "theme_color": "#3b3f6e",
    }


@router.post("/code")
async def send_code(
    request: Request,
    session: DatabaseSession,
    background: BackgroundTasks,
    email: Annotated[str, Form(max_length=255)],
) -> HTMLResponse:
    issued = await reviewers.issue_code(session, email)
    if issued is not None:
        reviewer, code = issued
        subject = "Your Nevo safeguarding code"
        line = "Use this code to sign in. It lasts ten minutes. Nevo will never ask you for it."
        # Sent afterwards, so the wait does not say whether the address is known.
        background.add_task(
            request.app.state.email_delivery.send,
            to=reviewer.email,
            subject=subject,
            text=f"{line}\n\n{code}\n",
            html=render_email(heading=subject, paragraphs=[line], code=code),
        )
    page = _code_page(email, "If that address belongs to a named reviewer, a code is on its way.")
    page.background = background
    return page


@router.post("/sign-in")
async def sign_in(
    session: DatabaseSession,
    email: Annotated[str, Form(max_length=255)],
    code: Annotated[str, Form(max_length=12)],
) -> Response:
    token = await reviewers.redeem_code(session, email, code)
    if token is None:
        return _code_page(email, "That code is wrong or has expired.")
    answer = RedirectResponse(PATH, status_code=303, headers=HEADERS)
    answer.set_cookie(
        COOKIE,
        token,
        max_age=int(reviewers.SESSION_LIFETIME.total_seconds()),
        path=PATH,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return answer


@router.post("/sign-out")
async def leave(session: DatabaseSession, token: Token = None) -> Response:
    if token:
        await reviewers.sign_out(session, token)
    answer = RedirectResponse(PATH, status_code=303, headers=HEADERS)
    answer.delete_cookie(COOKIE, path=PATH, secure=True, httponly=True, samesite="lax")
    return answer


class DeviceRequest(BaseModel):
    endpoint: str = Field(max_length=1000)


@router.post("/devices", status_code=204)
async def add_device(payload: DeviceRequest, reviewer: Reviewer, session: DatabaseSession) -> None:
    if not push_endpoint_allowed(payload.endpoint):
        raise HTTPException(422, detail={"code": "push_service_unknown"})
    await session.execute(
        insert(SafeguardingDevice)
        .values(reviewer_id=reviewer.id, endpoint=payload.endpoint)
        .on_conflict_do_update(index_elements=["endpoint"], set_={"reviewer_id": reviewer.id})
    )
    await session.commit()


@router.post("/{record_id}")
async def read(
    record_id: UUID,
    session: DatabaseSession,
    storage: Annotated[SealedStorage, Depends(sealed_storage)],
    token: Token = None,
) -> HTMLResponse:
    reviewer = await reviewers.signed_in(session, token)
    if reviewer is None:
        return _sign_in_page("Please sign in again.")
    try:
        record, contents = await open_record(session, storage, record_id, reviewer)
    except RecordNotFound:
        return _page("<h1>This entry is no longer kept</h1>", 404)
    words = contents.get("words")
    age = contents.get("age")
    who = escape(contents.get("name") or "A child") + (f", {age}" if age is not None else "")
    told = (
        "Their parent or guardian has been emailed, without what was written."
        if await parent_was_told(session, record)
        else "Their parent or guardian has not been told."
    )
    return _page(
        f"<h1>{escape(KINDS.get(record.concern, 'For review'))}</h1><section><h2>{who}</h2>"
        f"<p class='quiet'>Written {_when(record.created_at)}</p><p class='words'>"
        f"{escape(words) if words else 'What they wrote could not be kept.'}</p>"
        f"<p>{told} They were shown who to call.</p>"
        f"<p class='quiet'>Account: {escape(contents.get('email') or 'not known')}<br>"
        f"The check said: {escape(contents.get('reason') or 'nothing further')}<br>"
        f"Deleted on {_when(record.expires_at)}</p></section>"
        f"<p><a href='{PATH}'>Back to all entries</a></p>"
    )
