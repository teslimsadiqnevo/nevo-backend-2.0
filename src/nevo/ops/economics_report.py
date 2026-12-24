"""Operational costs are source-separated estimates, never provider balances.

Legacy attribution uses surviving current owners. Shared preparation is counted
once per lesson, and a class filter cannot manufacture an allocation of it.
"""

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from nevo.db.models.account import School, StudentClassEnrollment, User
from nevo.db.models.ai_gateway import AiGatewayCall
from nevo.db.models.content import ContentParseRun, Lesson
from nevo.db.models.media_usage import media_usage_events as media
from nevo.db.models.signal_event import LessonSession
from nevo.transformation_metrics.service import REPORTING_FLOOR

ROUTES = ("individual", "school", "unknown")
MAX_SOURCE_ROWS = 20_000
PROVIDERS = {"openai", "anthropic", "yarngpt", "claude", "gemini", "rule_based"}
OPERATIONS = {
    "synthesis",
    "job_read",
    "voice_catalogue",
    "image_generation",
    "generate",
    "generation",
    "safety",
    "edit",
    "moderation",
    "narrative",
    "lesson_generation",
    "adaptation",
}
KNOWN_ERRORS = {
    "insufficient_credits",
    "credit_limit",
    "rate_limit",
    "rate_limited",
    "timeout",
    "provider_unavailable",
    "safety_refusal",
    "content_policy_violation",
    "compliance_failed",
}


def _label(value: Any, allowed: set[str]) -> str:
    return str(value) if str(value) in allowed else "other"


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() and result >= 0 else None


def _money(values: dict[str, Decimal]) -> dict[str, str]:
    return {key: str(value) for key, value in sorted(values.items())}


def _currency(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str)
        and len(value) == 3
        and value.isascii()
        and value.isupper()
        and value.isalpha()
        else None
    )


def _small(people: set[Any]) -> bool:
    return 0 < len(people) < REPORTING_FLOOR


def _reason(row: dict[str, Any], *, gateway: bool = False) -> str | None:
    status = str(row.get("status"))
    if gateway:
        return _label(row.get("error_code"), KNOWN_ERRORS) if status == "failed" else None
    if status == "http_error":
        code = row.get("http_status")
        if code in {401, 402, 403, 408, 429}:
            return f"http_{code}"
        if isinstance(code, int) and 500 <= code < 600:
            return "http_5xx"
        return "http_other"
    return status if status in {"transport_error", "cancelled", "failed"} else None


def _costs(
    rows: list[dict[str, Any]],
    gateway: list[dict[str, Any]],
    prepared: list[dict[str, Any]],
    active: list[dict[str, Any]],
    *,
    route: str,
    awaiting: bool,
) -> dict[str, Any]:
    owners = {row["owner"] for row in rows + gateway if row.get("owner") is not None}
    suppressed = route == "individual" and _small(owners)
    if route == "individual":
        suppressed |= _small({row["owner"] for row in gateway if row.get("owner") is not None})
        partitions: dict[str, set[Any]] = defaultdict(set)
        for row in rows:
            owner = row.get("owner")
            if owner is None:
                continue
            if row["kind"] == "provider_call":
                partitions[f"currency:{row.get('currency') or 'unknown'}"].add(owner)
                if not row.get("first_charge", True) and row["status"] == "succeeded":
                    partitions["duplicate"].add(owner)
                if row["status"] == "succeeded" and (
                    _number(row.get("estimated_cost")) is None
                    or _currency(row.get("currency")) is None
                ):
                    partitions["unknown_price"].add(owner)
                if "charged_credits" in (row.get("usage") or {}):
                    partitions["charged_credits"].add(owner)
            else:
                partitions[f"cache:{row.get('medium')}:{row['status'] == 'cache_hit'}"].add(owner)
        suppressed |= any(_small(people) for people in partitions.values())
    totals: dict[str, Decimal] = defaultdict(Decimal)
    unknown, duplicates = 0, 0
    for row in rows:
        if row["kind"] != "provider_call":
            continue
        if not row.get("first_charge", True):
            duplicates += row["status"] == "succeeded"
            continue
        amount, currency = _number(row.get("estimated_cost")), _currency(row.get("currency"))
        if amount is None or currency is None:
            unknown += 1
        else:
            totals[currency] += amount
    gateway_total = sum(
        (_number(row.get("estimated_cost_usd")) or Decimal(0) for row in gateway), Decimal(0)
    )
    learners = {row["student"] for row in active}
    schools = {row["school"] for row in active if row.get("school") is not None}
    lessons = {row["lesson"] for row in prepared}
    learner_count = None if awaiting or not active or _small(learners) else len(learners)
    school_count = len(schools) if schools and not awaiting else None
    prepared_private = route == "individual" and _small(
        {row["owner"] for row in prepared if row.get("owner") is not None}
    )
    prepared_count = (
        len(lessons)
        if lessons and not awaiting and not suppressed and not prepared_private
        else None
    )
    denominators = {
        "preparedLessons": prepared_count,
        "activeLearners": learner_count,
        "activeSchools": school_count,
    }
    usable = not suppressed and not awaiting
    media_cost = _money(totals) if usable else {}
    units: dict[str, Any] = {}
    for name, denominator in (
        ("PreparedLesson", prepared_count),
        ("ActiveLearner", learner_count),
        ("ActiveSchool", school_count),
    ):
        units[f"mediaPer{name}"] = (
            _money({key: value / denominator for key, value in totals.items()})
            if usable and denominator
            else {}
        )
        units[f"gatewayUsdPer{name}"] = (
            str(gateway_total / denominator) if usable and denominator and gateway else None
        )
    cache: list[dict[str, Any]] = []
    for kind in ("audio", "image", "other"):
        selected = [
            row
            for row in rows
            if row["kind"] == "generation" and _label(row.get("medium"), {"audio", "image"}) == kind
        ]
        if not selected:
            continue
        population = {row["owner"] for row in selected if row.get("owner") is not None}
        if route == "individual" and _small(population):
            cache = []
            break
        hits = sum(row["status"] == "cache_hit" for row in selected)
        cache.append(
            {
                "assetType": kind,
                "runs": len(selected),
                "cacheHits": hits,
                "hitRate": hits / len(selected),
                "eligibleMisses": None,
            }
        )
    return {
        "status": "awaiting_period"
        if awaiting
        else "suppressed"
        if suppressed
        else "observed_estimates"
        if rows or gateway
        else "no_evidence",
        "suppressed": suppressed,
        "mediaEstimatedByCurrency": media_cost,
        "gatewayEstimatedUsd": str(gateway_total) if usable and gateway else None,
        "combinedEstimatedCost": None,
        "unknownMediaCostCalls": unknown if usable and rows else None,
        "duplicateChargesExcluded": duplicates if usable and rows else None,
        "denominators": denominators,
        "unitCosts": units,
        "cacheReuse": cache if usable else [],
        "textUploadClaim": {
            "status": "not_evaluable",
            "reason": (
                "gateway and media surfaces lack an exclusive non-overlap link; text "
                "estimate is shown separately"
            ),
        },
    }


def _providers(
    rows: list[dict[str, Any]], gateway: list[dict[str, Any]], *, route: str, awaiting: bool
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "awaiting_period"
        if awaiting
        else "observed"
        if rows or gateway
        else "no_evidence",
        "suppressed": False,
        "media": [],
        "gateway": [],
        "additionalRetryBill": None,
    }
    for source_name, sources in (
        ("media", [row for row in rows if row["kind"] == "provider_call"]),
        ("gateway", gateway),
    ):
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in sources:
            groups[
                (
                    _label(row.get("provider"), PROVIDERS),
                    _label(row.get("operation"), OPERATIONS)
                    if source_name == "media"
                    else "logical_request",
                )
            ].append(row)
        if route == "individual" and any(
            _small({row["owner"] for row in group if row.get("owner") is not None})
            for group in groups.values()
        ):
            result.update(status="suppressed", suppressed=True, media=[], gateway=[])
            return result
        for (provider, operation), group in sorted(groups.items()):
            failures: Counter[str] = Counter()
            latencies = []
            for row in group:
                if reason := _reason(row, gateway=source_name == "gateway"):
                    failures[reason] += 1
                latency = _number(row.get("latency_ms"))
                if latency is not None:
                    latencies.append(float(latency))
            # Failure partitions can disclose a small individual's activity.
            if route == "individual":
                partitions = [
                    {
                        row.get("owner")
                        for row in group
                        if _reason(row, gateway=source_name == "gateway") == reason
                    }
                    for reason in failures
                ]
                partitions += [
                    {row.get("owner") for row in group if row.get("status") == status}
                    for status in (
                        "succeeded",
                        "failed",
                        "fallback",
                        "http_error",
                        "transport_error",
                        "started",
                        "cancelled",
                    )
                ]
                partitions += [
                    {row.get("owner") for row in group if row.get("latency_ms") is not None},
                    {row.get("owner") for row in group if (row.get("attempt") or 0) > 1},
                    {row.get("owner") for row in group if (row.get("compliance_retries") or 0) > 0},
                ]
                if any(_small(people - {None}) for people in partitions):
                    result.update(status="suppressed", suppressed=True, media=[], gateway=[])
                    return result
            common = {
                "provider": provider,
                "accepted": sum(str(row["status"]) == "succeeded" for row in group),
                "failed": sum(
                    _reason(row, gateway=source_name == "gateway") is not None for row in group
                ),
                "medianLatencyMs": median(latencies) if latencies else None,
                "failureReasons": dict(sorted(failures.items())),
            }
            if source_name == "media":
                common.update(
                    operation=operation,
                    calls=len(group),
                    unfinished=sum(row["status"] == "started" for row in group),
                    retryAttempts=sum((row.get("attempt") or 0) > 1 for row in group),
                    polls=sum(row.get("operation") == "job_read" for row in group),
                )
            else:
                common.update(
                    logicalRequests=len(group),
                    fallbacks=sum(row["status"] == "fallback" for row in group),
                    complianceRetries=sum(row.get("compliance_retries") or 0 for row in group),
                )
            result[source_name].append(common)
    return result


def _credits(
    rows: list[dict[str, Any]], *, since: datetime, cutoff: datetime, suppressed: bool
) -> dict[str, Any]:
    observed = []
    for row in rows:
        usage = row.get("usage") or {}
        quantity = usage.get("charged_credits") if isinstance(usage, dict) else None
        if (
            row.get("provider") == "yarngpt"
            and row.get("operation") == "job_read"
            and row["kind"] == "provider_call"
            and row["status"] == "succeeded"
            and row.get("first_charge", True)
            and type(quantity) is int
            and quantity >= 0
        ):
            observed.append(quantity)
    days = (cutoff - since).total_seconds() / 86400
    available = bool(observed) and not suppressed and days > 0
    return {
        "status": "opening_balance_required",
        "openingBalance": None,
        "topUps": None,
        "currentBalance": None,
        "projectedExhaustion": None,
        "observedChargedCredits": sum(observed) if available else None,
        "terminalObservations": len(observed) if available else None,
        "observedCreditsPerDay": sum(observed) / days if available else None,
        "forecastConfidence": "unavailable",
        "requiredSource": (
            "authorized provider balance or audited opening balance and top-up ledger"
        ),
        "usageBasis": (
            "deduplicated successful YarnGPT terminal job-read charged-credit "
            "observations, not estimated synthesis characters"
        ),
    }


def assemble_report(
    media_rows: list[dict[str, Any]],
    gateway: list[dict[str, Any]],
    prepared: list[dict[str, Any]],
    active: list[dict[str, Any]],
    *,
    since: datetime,
    until: datetime,
    as_of: datetime,
    route: str = "all",
    class_id: UUID | None = None,
) -> dict[str, Any]:
    cutoff = min(until, as_of)
    awaiting = cutoff <= since
    routes = []
    for selected in ROUTES if route == "all" else (route,):
        rows = [row for row in media_rows if row["route"] == selected]
        calls = [row for row in gateway if row["route"] == selected]
        costs = _costs(
            rows,
            calls,
            [row for row in prepared if row["route"] == selected],
            [row for row in active if row["route"] == selected],
            route=selected,
            awaiting=awaiting,
        )
        providers = _providers(rows, calls, route=selected, awaiting=awaiting)
        credits = _credits(rows, since=since, cutoff=cutoff, suppressed=costs["suppressed"])
        if class_id is not None:
            costs = {
                "status": "class_allocation_unavailable",
                "suppressed": False,
                "mediaEstimatedByCurrency": {},
                "gatewayEstimatedUsd": None,
                "combinedEstimatedCost": None,
                "unknownMediaCostCalls": None,
                "duplicateChargesExcluded": None,
                "denominators": {
                    "preparedLessons": None,
                    "activeLearners": None,
                    "activeSchools": None,
                },
                "unitCosts": {},
                "cacheReuse": [],
                "textUploadClaim": {"status": "not_evaluable"},
            }
            providers = {
                "status": "class_allocation_unavailable",
                "suppressed": False,
                "media": [],
                "gateway": [],
                "additionalRetryBill": None,
            }
            credits = _credits([], since=since, cutoff=cutoff, suppressed=True)
        routes.append(
            {"route": selected, "costs": costs, "providers": providers, "credits": credits}
        )
    return {
        "from": since.isoformat(),
        "until": until.isoformat(),
        "asOf": as_of.isoformat(),
        "observedUntil": cutoff.isoformat(),
        "reportingFloor": REPORTING_FLOOR,
        "routes": routes,
        "coverage": {
            "periodStatus": "awaiting_period" if awaiting else "observed_window",
            "attributionBasis": (
                "surviving current lesson owner/school and retained gateway context, not "
                "event-time membership"
            ),
            "sourceRowLimit": MAX_SOURCE_ROWS,
            "classCostAllocationAvailable": False,
            "creditBalanceVerified": False,
            "costInclusion": (
                "recorded non-null currency estimates on first-charge provider-call rows; "
                "unknown/unpriced call counts include unfinished and failed observations"
            ),
            "preparedLessonBasis": (
                "distinct retained lessons whose text parse completed in the period; "
                "not proof that every media asset or review was ready"
            ),
        },
        "limitations": [
            (
                "Media estimates and gateway USD estimates remain separate because an "
                "exclusive non-overlap accounting link is absent; unknown prices and "
                "missing currencies are not zero spend."
            ),
            (
                "Media charges are deduplicated by the first successful charge key across "
                "all time, before period/route filtering. Existing ledger charge "
                "identities are preserved."
            ),
            (
                "Prepared lessons are distinct lessons with a retained successful parse "
                "completed during the observed window; repeat preparations count once per "
                "lesson, and deleted lessons cannot be reconstructed."
            ),
            (
                "Active learner means a non-synthetic, non-purged student with a recorded "
                "lesson-session start in the period, not active effort. Active schools "
                "are those learners' currently attributed schools."
            ),
            (
                "Period spend per active learner/school is an operational ratio, not the "
                "individual learner's attributable bill. Shared school preparation is "
                "never multiplied by enrollment."
            ),
            (
                "Legacy records without surviving attribution remain unknown. Removed "
                "synthetic/purged ownership cannot be reconstructed from content-free "
                "media rows."
            ),
            (
                "Class-level costs are unavailable because shared lesson/provider charges "
                "have no exclusive allocation rule."
            ),
            (
                "Asset cache hits are recorded generation cache outcomes; missing cache- "
                "eligibility and miss reasons prevent an eligible-reuse rate. Prompt- "
                "cache tokens are different evidence."
            ),
            (
                "Gateway records summarize logical requests and compliance retries, not "
                "every upstream attempt; media HTTP attempts include job polls. Extra "
                "retry billing is unavailable."
            ),
            (
                "Credits show retained charged observations only. Missing usage, an "
                "absent opening balance/top-up ledger, and future demand prevent exact "
                "balance or exhaustion forecasts."
            ),
            (
                "The text upload-cost claim cannot be confirmed by summing overlapping "
                "surfaces or conflating a whole lesson with upload-only work."
            ),
        ],
    }


async def _rows(session: AsyncSession, statement: Any) -> list[dict[str, Any]]:
    records = [
        dict(row)
        for row in (await session.execute(statement.limit(MAX_SOURCE_ROWS + 1))).mappings()
    ]
    if len(records) > MAX_SOURCE_ROWS:
        raise ValueError("report_row_limit_exceeded")
    return records


def _route(account: Any, school: Any) -> Any:
    return case(
        (and_(account == "individual", school.is_(None)), "individual"),
        (school.is_not(None), "school"),
        else_="unknown",
    )


def _owner_conditions() -> list[Any]:
    return [
        or_(User.id.is_(None), and_(User.synthetic.is_(False), User.retention_purged_at.is_(None))),
        or_(School.id.is_(None), School.synthetic.is_(False)),
    ]


async def build_economics_report(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    route: str = "all",
    school_id: UUID | None = None,
    class_id: UUID | None = None,
) -> dict[str, Any]:
    if (
        route not in {"all", *ROUTES}
        or since.tzinfo is None
        or until.tzinfo is None
        or not since < until
        or until - since > timedelta(days=366)
    ):
        raise ValueError("invalid_report_period_or_route")
    as_of = datetime.now(UTC)
    cutoff = min(until, as_of)
    if cutoff <= since or class_id is not None:
        return assemble_report(
            [], [], [], [], since=since, until=until, as_of=as_of, route=route, class_id=class_id
        )
    ranked = (
        select(
            media.c.id,
            func.row_number()
            .over(partition_by=media.c.charge_key, order_by=(media.c.occurred_at, media.c.id))
            .label("position"),
        )
        .where(media.c.charge_key.is_not(None), media.c.status == "succeeded")
        .subquery()
    )
    first = select(ranked.c.id).where(ranked.c.position == 1)
    media_route = _route(User.account_type, Lesson.school_id)
    media_conditions = [
        media.c.occurred_at >= since,
        media.c.occurred_at < cutoff,
        *_owner_conditions(),
    ]
    if route != "all":
        media_conditions.append(media_route == route)
    if school_id is not None:
        media_conditions.append(Lesson.school_id == school_id)
    media_rows = await _rows(
        session,
        select(
            media,
            User.id.label("owner"),
            media_route.label("route"),
            or_(media.c.charge_key.is_(None), media.c.id.in_(first)).label("first_charge"),
        )
        .outerjoin(Lesson, Lesson.id == media.c.lesson_id)
        .outerjoin(User, User.id == Lesson.created_by_user_id)
        .outerjoin(School, School.id == Lesson.school_id)
        .where(*media_conditions),
    )
    for row in media_rows:
        began, ended = row["occurred_at"], row.get("completed_at")
        row["latency_ms"] = (
            (ended - began).total_seconds() * 1000
            if ended is not None and began <= ended < cutoff
            else None
        )
        if ended is None or ended >= cutoff:
            row.update(status="started", estimated_cost=None, usage={})
    call = AiGatewayCall
    subject = aliased(User)
    gateway_route = _route(User.account_type, call.school_id)
    gateway_conditions = [
        call.created_at >= since,
        call.created_at < cutoff,
        *_owner_conditions(),
        ~exists().where(
            subject.id == call.student_id,
            or_(subject.synthetic.is_(True), subject.retention_purged_at.is_not(None)),
        ),
    ]
    if route != "all":
        gateway_conditions.append(gateway_route == route)
    if school_id is not None:
        gateway_conditions.append(call.school_id == school_id)
    gateway = await _rows(
        session,
        select(
            call.provider,
            call.status,
            call.estimated_cost_usd,
            call.latency_ms,
            call.compliance_retries,
            call.error_code,
            User.id.label("owner"),
            gateway_route.label("route"),
        )
        .join(User, User.id == call.requester_user_id)
        .outerjoin(School, School.id == call.school_id)
        .where(*gateway_conditions),
    )
    lesson_route = _route(User.account_type, Lesson.school_id)
    prepared_conditions = [
        ContentParseRun.completed_at >= since,
        ContentParseRun.completed_at < cutoff,
        ContentParseRun.status == "completed",
        *_owner_conditions(),
    ]
    if route != "all":
        prepared_conditions.append(lesson_route == route)
    if school_id is not None:
        prepared_conditions.append(Lesson.school_id == school_id)
    prepared = await _rows(
        session,
        select(Lesson.id.label("lesson"), User.id.label("owner"), lesson_route.label("route"))
        .select_from(ContentParseRun)
        .join(Lesson, Lesson.id == ContentParseRun.lesson_id)
        .join(User, User.id == Lesson.created_by_user_id)
        .outerjoin(School, School.id == Lesson.school_id)
        .where(*prepared_conditions),
    )
    active_route = _route(User.account_type, User.school_id)
    active_conditions = [
        LessonSession.started_at >= since,
        LessonSession.started_at < cutoff,
        LessonSession.session_type == "lesson",
        LessonSession.lesson_id.is_not(None),
        User.role == "student",
        *_owner_conditions(),
    ]
    if route != "all":
        active_conditions.append(active_route == route)
    if school_id is not None:
        active_conditions.append(User.school_id == school_id)
    if class_id is not None:
        active_conditions.append(
            exists().where(
                StudentClassEnrollment.student_id == User.id,
                StudentClassEnrollment.class_id == class_id,
            )
        )
    active = await _rows(
        session,
        select(
            User.id.label("student"), User.school_id.label("school"), active_route.label("route")
        )
        .select_from(LessonSession)
        .join(User, User.id == LessonSession.student_id)
        .outerjoin(School, School.id == User.school_id)
        .where(*active_conditions),
    )
    return assemble_report(
        media_rows, gateway, prepared, active, since=since, until=until, as_of=as_of, route=route
    )
