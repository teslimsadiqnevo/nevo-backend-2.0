"""Private platform-wide media accounting, never a school-admin permission."""

import csv
import io
import json
import secrets
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from nevo.api.dependencies import DatabaseSession
from nevo.db.models.media_usage import media_usage_events as events
from nevo.ops import dashboard
from nevo.ops.config import OpsSettings
from nevo.ops.dashboard import pages
from nevo.ops.dashboard.shell import CONTENT_SECURITY_POLICY, Period
from nevo.ops.media_usage import report

router = APIRouter(prefix="/api/ops/media-usage", tags=["intelligence"])
basic_auth = HTTPBasic(auto_error=False)


def ops_access(
    response: Response,
    key: Annotated[str | None, Header(alias="X-Nevo-Ops-Key")] = None,
    basic: Annotated[HTTPBasicCredentials | None, Depends(basic_auth)] = None,
) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Authorization, X-Nevo-Ops-Key"
    expected = OpsSettings().report_key
    if expected is None:
        raise HTTPException(503, detail={"code": "ops_reports_not_configured"})
    candidate = key or (basic.password if basic and basic.username == "ops" else "")
    if not secrets.compare_digest(candidate.encode(), expected.get_secret_value().encode()):
        raise HTTPException(
            401,
            detail={"code": "ops_access_required"},
            headers={"WWW-Authenticate": 'Basic realm="Nevo Ops"'},
        )


def holds_api_shape_key(basic: HTTPBasicCredentials | None) -> bool:
    """Whether this is the frontend CI's login, which reads the API's shape.

    Its own key, so CI never holds the ops key. False when none is set.
    """

    expected = OpsSettings().api_shape_key
    if expected is None or basic is None or basic.username != "ci":
        return False
    return secrets.compare_digest(basic.password.encode(), expected.get_secret_value().encode())


def holds_ops_key(request: Request) -> bool:
    """Whether a request carries the ops key, without refusing it if not.

    The same key and the same two ways to send it as ops_access: the
    X-Nevo-Ops-Key header, or basic auth as "ops". False when no key is set.
    """

    expected = OpsSettings().report_key
    if expected is None:
        return False
    candidate = request.headers.get("X-Nevo-Ops-Key") or ""
    authorization = request.headers.get("Authorization") or ""
    if not candidate and authorization.lower().startswith("basic "):
        import base64
        import binascii

        try:
            user, _, password = (
                base64.b64decode(authorization[6:].strip()).decode("utf-8").partition(":")
            )
        except (binascii.Error, UnicodeDecodeError):
            return False
        candidate = password if user == "ops" else ""
    return bool(candidate) and secrets.compare_digest(
        candidate.encode(), expected.get_secret_value().encode()
    )


class UsageGroup(BaseModel):
    medium: str
    provider: str | None
    model: str | None
    operation: str | None
    runs: int
    cacheHits: int
    assetWrites: int
    calls: int
    retries: int
    failed: int
    unfinished: int
    unknownCostCalls: int
    usageTotals: dict[str, int]
    uniqueAcceptedCharacters: int
    estimatedCost: dict[str, Decimal]
    #: Why records failed: "http_402" and the like for a provider's refusal,
    #: the error's class name otherwise.
    failureReasons: dict[str, int] = Field(default_factory=dict)
    #: Accepted calls recorded without a price.
    unpricedAccepted: int = 0
    unpricedUnresolved: int = 0
    #: Those calls priced at today's rates. Kept apart from estimatedCost,
    #: which is only what was priced when the call was made.
    costAtCurrentRates: dict[str, Decimal] = Field(default_factory=dict)
    chargedCredits: int = 0
    jobsWithExactCredits: int = 0


class LessonUsage(BaseModel):
    lessonId: str | None
    calls: int
    runs: int
    failed: int
    estimatedCost: dict[str, Decimal]
    costAtCurrentRates: dict[str, Decimal]
    unpricedAccepted: int
    unpricedUnresolved: int = 0


class DailyUsage(BaseModel):
    date: date
    medium: str
    provider: str | None
    runs: int
    cacheHits: int
    assetWrites: int
    calls: int
    failed: int
    characters: int
    estimatedCost: dict[str, Decimal]
    costAtCurrentRates: dict[str, Decimal] = Field(default_factory=dict)


class AssetCount(BaseModel):
    references: int
    distinctReferencedAssets: int


class UsageReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    since: datetime = Field(alias="from")
    until: datetime
    groups: list[UsageGroup]
    lessons: list[LessonUsage] = Field(default_factory=list)
    #: Per UTC day, medium and provider (None for generation runs).
    daily: list[DailyUsage] = Field(default_factory=list)
    trackingStartedAt: datetime | None
    distinctAssetsWrittenInWindow: dict[str, int]
    currentAssetInventory: dict[str, AssetCount]
    inventoryBasis: str
    costBasis: str
    historicalCallsReconstructed: Literal[False]


def window(since: datetime | None, until: datetime | None) -> tuple[datetime, datetime]:
    end = until or datetime.now(UTC)
    start = since or end - timedelta(days=30)
    if (
        start.tzinfo is None
        or end.tzinfo is None
        or not start < end
        or end - start > timedelta(days=366)
    ):
        raise HTTPException(
            422,
            detail={
                "code": "invalid_reporting_range",
                "message": "Use timezone-aware dates spanning at most 366 days.",
            },
        )
    return start, end


def engine_for(session: AsyncSession) -> AsyncEngine:
    if not isinstance(session.bind, AsyncEngine):
        raise HTTPException(503, detail={"code": "database_unavailable"})
    return session.bind


@router.get("", response_model=UsageReport, dependencies=[Depends(ops_access)])
async def media_usage(
    session: DatabaseSession,
    since: Annotated[datetime | None, Query(alias="from")] = None,
    until: datetime | None = None,
) -> UsageReport:
    start, end = window(since, until)
    return UsageReport.model_validate(await report(engine_for(session), start, end))


HTML_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "Referrer-Policy": "no-referrer",
    "Vary": "Authorization, X-Nevo-Ops-Key",
}
FONT_PATH = Path(dashboard.__file__).parent / "assets" / "inter-latin.woff2"
SCRIPT_PATH = Path(dashboard.__file__).parent / "assets" / "dashboard.js"


def html(body: str) -> HTMLResponse:
    return HTMLResponse(body, headers=HTML_HEADERS)


def as_date(value: date | datetime | None) -> date | None:
    if isinstance(value, datetime):
        return value.astimezone(UTC).date() if value.tzinfo else value.date()
    return value


def view_period(
    since: Annotated[date | datetime | None, Query(alias="from")] = None,
    until: date | datetime | None = None,
) -> Period:
    """Whole UTC days for the dashboard: the last 30 unless the page says."""
    last = as_date(until) or datetime.now(UTC).date()
    first = as_date(since) or (last - timedelta(days=29))
    if last == date.max or first > last or (last - first).days > 365:
        raise HTTPException(
            422,
            detail={
                "code": "invalid_reporting_range",
                "message": "Pick a start on or before the end, at most 366 days apart.",
            },
        )
    return Period(first, last)


ViewPeriod = Annotated[Period, Depends(view_period)]


async def period_report(session: AsyncSession, period: Period) -> dict[str, Any]:
    start = datetime.combine(period.first, time.min, tzinfo=UTC)
    end = datetime.combine(period.last + timedelta(days=1), time.min, tzinfo=UTC)
    data = await media_usage(session, start, end)
    return data.model_dump(by_alias=False)


@router.get("/view", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_usage_view(
    session: DatabaseSession,
    period: ViewPeriod,
    sort: Annotated[str, Query(max_length=20)] = "calls",
    direction: Annotated[Literal["asc", "desc"], Query(alias="dir")] = "desc",
) -> HTMLResponse:
    data = await period_report(session, period)
    if period.first.toordinal() > period.days:
        previous = Period(
            period.first - timedelta(days=period.days), period.first - timedelta(days=1)
        )
        data["previous"] = await period_report(session, previous)
    return html(pages.overview(data, period, sort, direction))


@router.get("/view/images", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_images_view(session: DatabaseSession, period: ViewPeriod) -> HTMLResponse:
    return html(pages.images(await period_report(session, period), period))


@router.get("/view/audio", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_audio_view(session: DatabaseSession, period: ViewPeriod) -> HTMLResponse:
    return html(pages.audio(await period_report(session, period), period))


@router.get("/view/assets", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_assets_view(session: DatabaseSession, period: ViewPeriod) -> HTMLResponse:
    return html(pages.assets(await period_report(session, period), period))


@router.get("/view/health", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_health_view(request: Request, period: ViewPeriod) -> HTMLResponse:
    # Imported here: nevo.main imports this module to mount its router.
    from nevo.main import _health_detail
    from nevo.ops.dashboard.diagnostics import snapshot

    engine = getattr(request.app.state, "db_engine", None)
    return html(pages.health(await _health_detail(request), period, await snapshot(engine)))


@router.get("/view/assets/dashboard.js", include_in_schema=False)
async def dashboard_script() -> FileResponse:
    return FileResponse(
        SCRIPT_PATH,
        media_type="application/javascript",
        headers={
            "Cache-Control": "public, max-age=0, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/view/assets/inter-latin.woff2", include_in_schema=False)
async def dashboard_font() -> FileResponse:
    # Inter (SIL Open Font License), the frontend's UI font. Public, like the
    # logo at /email-assets: it carries nothing about Nevo's data.
    return FileResponse(
        FONT_PATH,
        media_type="font/woff2",
        headers={"Cache-Control": "public, max-age=604800, immutable"},
    )


class RateCycle(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    since: datetime = Field(alias="from")
    until: datetime
    paidAmount: Decimal = Field(gt=0, max_digits=16, decimal_places=6)
    refunds: Decimal = Field(default=Decimal(0), ge=0, max_digits=16, decimal_places=6)
    currency: str = Field(pattern="^[A-Z]{3}$")
    fullyConsumed: Literal[True]
    zeroOpeningBalance: Literal[True]
    exclusiveNarrationUse: Literal[True]
    trackingCoveredWholeCycle: Literal[True]


class EffectiveRate(BaseModel):
    observedCharacters: int
    netPaidAmount: Decimal
    currency: str
    effectivePer1000Characters: Decimal
    basis: Literal["effective_cost_per_observed_accepted_character"]
    officialProviderRate: Literal[False] = False
    appliesAutomatically: Literal[False] = False


@router.post("/effective-rate", response_model=EffectiveRate, dependencies=[Depends(ops_access)])
async def effective_narration_rate(payload: RateCycle, session: DatabaseSession) -> EffectiveRate:
    return await effective_rate(payload, session)


async def effective_rate(payload: RateCycle, session: AsyncSession) -> EffectiveRate:
    start, end = window(payload.since, payload.until)
    if end > datetime.now(UTC) or payload.refunds >= payload.paidAmount:
        raise HTTPException(422, detail={"code": "invalid_closed_cycle"})
    uncertain = await session.scalar(
        select(func.count())
        .select_from(events)
        .where(
            events.c.provider == "yarngpt",
            events.c.operation == "synthesis",
            events.c.occurred_at >= start,
            events.c.occurred_at < end,
            (events.c.status.in_(["started", "transport_error", "cancelled"]))
            | (events.c.http_status >= 500)
            | ((events.c.status == "succeeded") & events.c.charge_key.is_(None)),
        )
    )
    if uncertain:
        raise HTTPException(409, detail={"code": "usage_cycle_requires_reconciliation"})
    data = await report(engine_for(session), start, end)
    characters = sum(
        group["uniqueAcceptedCharacters"]
        for group in data["groups"]
        if group["provider"] == "yarngpt" and group["operation"] == "synthesis"
    )
    if not characters:
        raise HTTPException(409, detail={"code": "no_observed_characters"})
    net = payload.paidAmount - payload.refunds
    return EffectiveRate(
        observedCharacters=characters,
        netPaidAmount=net,
        currency=payload.currency,
        effectivePer1000Characters=net * 1000 / characters,
        basis="effective_cost_per_observed_accepted_character",
    )


RATE_ERRORS = {
    "invalid_closed_cycle": (
        "The cycle must have ended already, and refunds must be less than what was paid."
    ),
    "usage_cycle_requires_reconciliation": (
        "Some YarnGPT calls in this cycle have an uncertain outcome, so the rate would be wrong. "
        "Reconcile them with YarnGPT's usage first."
    ),
    "no_observed_characters": "Nevo recorded no accepted characters in this cycle.",
    "invalid_reporting_range": "Use a cycle of at most 366 days, with the start before the end.",
}
RATE_FIELDS = (
    "cycleFrom",
    "cycleUntil",
    "paidAmount",
    "refunds",
    "currency",
    "fullyConsumed",
    "zeroOpeningBalance",
    "exclusiveNarrationUse",
    "trackingCoveredWholeCycle",
)


@router.get("/view/narration-rate", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def narration_rate_view(
    request: Request, session: DatabaseSession, period: ViewPeriod
) -> HTMLResponse:
    form = {
        name: request.query_params[name][:40]
        for name in RATE_FIELDS
        if name in request.query_params
    }
    if "currency" not in form:
        form["currency"] = "NGN"
    result: dict[str, Any] | None = None
    error: str | None = None
    if request.query_params.get("run"):
        try:
            first = date.fromisoformat(form.get("cycleFrom", ""))
            last = date.fromisoformat(form.get("cycleUntil", ""))
            cycle = RateCycle.model_validate(
                {
                    "from": datetime.combine(first, time.min, tzinfo=UTC),
                    "until": datetime.combine(last + timedelta(days=1), time.min, tzinfo=UTC),
                    "paidAmount": form.get("paidAmount", ""),
                    "refunds": form.get("refunds") or "0",
                    "currency": form.get("currency", "").upper(),
                    **{name: form.get(name) == "true" for name in RATE_FIELDS[5:]},
                }
            )
            result = (await effective_rate(cycle, session)).model_dump()
        except (ValueError, ValidationError):
            error = "Check the dates and amounts, and confirm all four statements about the cycle."
        except HTTPException as refused:
            detail: dict[str, Any] = refused.detail if isinstance(refused.detail, dict) else {}
            error = RATE_ERRORS.get(str(detail.get("code")), "Nevo could not work out a rate.")
    return html(pages.narration_rate(period, form, result, error))


@router.get("/view/export/{dataset}", dependencies=[Depends(ops_access)])
async def media_export(
    dataset: Literal["records", "daily", "lessons"], session: DatabaseSession, period: ViewPeriod
) -> Response:
    data = await period_report(session, period)
    rows = data[{"records": "groups", "daily": "daily", "lessons": "lessons"}[dataset]]
    output = io.StringIO(newline="")
    export_models: dict[str, type[BaseModel]] = {
        "records": UsageGroup,
        "daily": DailyUsage,
        "lessons": LessonUsage,
    }
    columns = list(rows[0]) if rows else list(export_models[dataset].model_fields)
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in rows:
        values = []
        for column in columns:
            value = row[column]
            cell = (
                json.dumps(value, default=str, sort_keys=True)
                if isinstance(value, dict)
                else str(value if value is not None else "")
            )
            # Spreadsheet apps interpret leading operators as formulas, even in quoted CSV.
            if cell.lstrip().startswith(("=", "+", "-", "@")) or cell.startswith(("\t", "\r")):
                cell = "'" + cell
            values.append(cell)
        writer.writerow(values)
    return Response(
        output.getvalue(),
        media_type="text/csv",
        headers={
            **HTML_HEADERS,
            "Content-Disposition": f'attachment; filename="media-{dataset}-{period.first}.csv"',
        },
    )


@router.get("/view/lessons", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_lessons_view(session: DatabaseSession, period: ViewPeriod) -> HTMLResponse:
    return html(pages.lessons(await period_report(session, period), period))


@router.get("/view/reconcile", response_class=HTMLResponse, dependencies=[Depends(ops_access)])
async def media_reconcile_view(
    session: DatabaseSession,
    period: ViewPeriod,
    currency: Annotated[str, Query(pattern="^[A-Z]{3}$")] = "USD",
    paid: Annotated[Decimal | None, Query(ge=0, max_digits=16, decimal_places=4)] = None,
    provider: Literal["openai", "anthropic", "yarngpt"] = "openai",
) -> HTMLResponse:
    return html(
        pages.reconcile(await period_report(session, period), period, currency, paid, provider)
    )
