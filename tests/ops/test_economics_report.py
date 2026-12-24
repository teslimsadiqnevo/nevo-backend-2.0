"""Accounting stays source-separated, deduplicated and honest about missing balances."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from nevo.ops import economics_report as report
from tests.ops.test_learning_outcomes import postgres as postgres_fixture

postgres = postgres_fixture
SINCE = datetime(2026, 12, 1, tzinfo=UTC)
UNTIL = datetime(2026, 12, 20, tzinfo=UTC)
AS_OF = datetime(2026, 12, 24, tzinfo=UTC)


def media(owner=None, **values):
    return {
        "owner": owner or uuid4(),
        "route": "school",
        "kind": "provider_call",
        "provider": "yarngpt",
        "operation": "synthesis",
        "medium": "audio",
        "status": "succeeded",
        "estimated_cost": Decimal("2"),
        "currency": "NGN",
        "first_charge": True,
        "usage": {},
        "attempt": 1,
        "latency_ms": 100,
        **values,
    }


def gateway(owner=None, **values):
    return {
        "owner": owner or uuid4(),
        "route": "school",
        "provider": "claude",
        "status": "succeeded",
        "estimated_cost_usd": Decimal("0.01"),
        "latency_ms": 200,
        "compliance_retries": 0,
        "error_code": None,
        **values,
    }


def assembled(rows=(), calls=(), prepared=(), active=(), **options):
    return report.assemble_report(
        list(rows),
        list(calls),
        list(prepared),
        list(active),
        since=SINCE,
        until=UNTIL,
        as_of=AS_OF,
        **options,
    )


def school(body):
    return next(row for row in body["routes"] if row["route"] == "school")


def test_money_sources_and_currencies_are_not_combined_and_unknown_prices_are_not_free():
    rows = [
        media(),
        media(currency="USD", estimated_cost="1.25"),
        media(estimated_cost=None),
        media(currency=None, estimated_cost="10000"),
    ]
    costs = school(assembled(rows, [gateway()]))["costs"]
    assert costs["mediaEstimatedByCurrency"] == {"NGN": "2", "USD": "1.25"}
    assert costs["gatewayEstimatedUsd"] == "0.01"
    assert costs["combinedEstimatedCost"] is None
    assert costs["unknownMediaCostCalls"] == 2
    assert costs["textUploadClaim"]["status"] == "not_evaluable"


def test_duplicate_charge_and_terminal_credits_are_deduplicated_without_character_guessing():
    rows = [
        media(operation="job_read", usage={"charged_credits": 88}, estimated_cost=0),
        media(operation="job_read", usage={"charged_credits": 88}, first_charge=False),
        media(usage={"characters": 9999}),
    ]
    body = school(assembled(rows))
    assert body["costs"]["duplicateChargesExcluded"] == 1
    assert body["credits"]["observedChargedCredits"] == 88
    assert body["credits"]["terminalObservations"] == 1
    assert body["credits"]["observedCreditsPerDay"] == pytest.approx(88 / 19)
    assert body["credits"]["currentBalance"] is None
    assert body["credits"]["topUps"] is None
    assert body["credits"]["projectedExhaustion"] is None
    assert body["credits"]["forecastConfidence"] == "unavailable"


def test_failed_or_nonterminal_credit_payloads_do_not_become_charges():
    rows = [
        media(status="http_error", usage={"charged_credits": 100}),
        media(operation="job_read", status="started", usage={"charged_credits": 100}),
        media(operation="synthesis", usage={"charged_credits": 100}),
        media(operation="job_read", usage={"charged_credits": True}),
    ]
    assert school(assembled(rows))["credits"]["observedChargedCredits"] is None


def test_shared_lesson_is_counted_once_and_unit_ratios_use_distinct_active_learners():
    lesson = uuid4()
    prepared = [{"route": "school", "lesson": lesson}] * 20
    people = [uuid4() for _ in range(5)]
    active = [
        {"route": "school", "student": person, "school": "shared-school"}
        for person in people
        for _ in range(3)
    ]
    costs = school(
        assembled([media(estimated_cost="10")], [gateway(estimated_cost_usd="5")], prepared, active)
    )["costs"]
    assert costs["denominators"] == {"preparedLessons": 1, "activeLearners": 5, "activeSchools": 1}
    assert costs["unitCosts"]["mediaPerPreparedLesson"] == {"NGN": "10"}
    assert costs["unitCosts"]["mediaPerActiveLearner"] == {"NGN": "2"}
    assert costs["unitCosts"]["gatewayUsdPerActiveLearner"] == "1"


def test_small_learner_denominator_is_withheld_and_not_used_to_calculate_a_unit_cost():
    active = [{"route": "school", "student": uuid4(), "school": uuid4()} for _ in range(4)]
    costs = school(assembled([media()], active=active))["costs"]
    assert costs["denominators"]["activeLearners"] is None
    assert costs["unitCosts"]["mediaPerActiveLearner"] == {}


def test_individual_money_requires_distinct_people_and_small_currency_partitions_hide_totals():
    rows = [media(route="individual") for _ in range(4)] * 5
    body = assembled(rows)
    individual = next(row for row in body["routes"] if row["route"] == "individual")
    assert individual["costs"]["status"] == "suppressed"
    assert individual["costs"]["mediaEstimatedByCurrency"] == {}
    rows = [media(route="individual") for _ in range(5)]
    rows.append(media(route="individual", currency="USD"))
    individual = assembled(rows, route="individual")["routes"][0]
    assert individual["costs"]["mediaEstimatedByCurrency"] == {}


def test_one_individual_credit_observation_cannot_hide_inside_a_large_cost_population():
    rows = [media(route="individual") for _ in range(5)]
    rows[0].update(operation="job_read", usage={"charged_credits": 88})
    individual = assembled(rows, route="individual")["routes"][0]
    assert individual["credits"]["observedChargedCredits"] is None


def test_recorded_cache_hits_are_not_eligibility_rates_or_prompt_tokens():
    rows = [
        media(kind="generation", status="cache_hit"),
        media(kind="generation"),
        media(kind="generation", medium="image", status="cache_hit"),
    ]
    cache = school(assembled(rows))["costs"]["cacheReuse"]
    assert cache[0] == {
        "assetType": "audio",
        "runs": 2,
        "cacheHits": 1,
        "hitRate": 0.5,
        "eligibleMisses": None,
    }
    assert cache[1]["assetType"] == "image"


def test_provider_attempts_polls_logical_requests_and_extra_retry_bill_are_separate():
    rows = [
        media(operation="job_read", attempt=7),
        media(status="http_error", http_status=429),
        media(status="transport_error", error_type="private:connection-string"),
    ]
    body = school(assembled(rows, [gateway(compliance_retries=2, status="fallback")]))
    provider = body["providers"]
    assert sum(row["calls"] for row in provider["media"]) == 3
    assert sum(row["polls"] for row in provider["media"]) == 1
    assert sum(row["retryAttempts"] for row in provider["media"]) == 1
    assert provider["gateway"][0]["logicalRequests"] == 1
    assert provider["gateway"][0]["accepted"] == 0
    assert provider["gateway"][0]["fallbacks"] == 1
    assert provider["gateway"][0]["complianceRetries"] == 2
    assert provider["additionalRetryBill"] is None
    assert "private:connection-string" not in json.dumps(body)


def test_unknown_provider_operation_and_gateway_failure_text_are_never_exported():
    row = media(
        provider="private-name", operation="private-content", status="http_error", http_status=512
    )
    call = gateway(status="failed", error_code="private error text")
    body = school(assembled([row], [call]))
    assert body["providers"]["media"][0]["provider"] == "other"
    assert body["providers"]["media"][0]["failureReasons"] == {"http_5xx": 1}
    assert body["providers"]["gateway"][0]["failureReasons"] == {"other": 1}
    assert "private" not in json.dumps(body)


def test_small_individual_provider_partition_withholds_the_full_provider_family():
    rows = [media(route="individual") for _ in range(5)]
    rows[0].update(status="http_error", http_status=429)
    provider = assembled(rows, route="individual")["routes"][0]["providers"]
    assert provider["status"] == "suppressed"
    assert provider["media"] == provider["gateway"] == []


def test_gateway_money_from_one_person_is_withheld_even_when_media_has_a_large_population():
    rows = [media(route="individual") for _ in range(5)]
    body = assembled(rows, [gateway(route="individual")], route="individual")["routes"][0]
    assert body["costs"]["gatewayEstimatedUsd"] is None
    assert body["costs"]["status"] == "suppressed"


def test_class_cost_allocation_is_not_invented_from_shared_lessons():
    body = school(assembled([media()], class_id=uuid4()))
    assert body["costs"]["status"] == "class_allocation_unavailable"
    assert body["costs"]["mediaEstimatedByCurrency"] == {}
    assert body["credits"]["observedChargedCredits"] is None


class Session:
    def __init__(self, *sources):
        self.sources = iter(sources or [[], [], [], []])
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        rows = next(self.sources)
        return type("Result", (), {"mappings": lambda self: rows})()


async def test_queries_are_capped_and_global_charge_rank_precedes_period_filter():
    session = Session()
    await report.build_economics_report(session, since=SINCE, until=UNTIL)
    assert len(session.statements) == 4
    sql = str(session.statements[0].compile(dialect=postgresql.dialect()))
    assert "row_number() OVER (PARTITION BY media_usage_events.charge_key" in sql
    assert "synthetic" in sql and "retention_purged_at" in sql
    assert all(
        statement._limit_clause.value == report.MAX_SOURCE_ROWS + 1
        for statement in session.statements
    )


async def test_source_overflow_requests_narrower_filters():
    with pytest.raises(ValueError, match="report_row_limit_exceeded"):
        await report.build_economics_report(
            Session([{}] * (report.MAX_SOURCE_ROWS + 1)), since=SINCE, until=UNTIL
        )


async def test_later_completion_does_not_backdate_success_cost_credits_or_latency():
    row = media(
        occurred_at=SINCE + timedelta(days=1),
        completed_at=UNTIL + timedelta(days=1),
        operation="job_read",
        usage={"charged_credits": 88},
    )
    body = await report.build_economics_report(Session([row], [], [], []), since=SINCE, until=UNTIL)
    assert school(body)["costs"]["mediaEstimatedByCurrency"] == {}
    assert school(body)["costs"]["unknownMediaCostCalls"] == 1
    assert school(body)["providers"]["media"][0]["unfinished"] == 1
    assert school(body)["providers"]["media"][0]["medianLatencyMs"] is None
    assert school(body)["credits"]["observedChargedCredits"] is None


async def test_future_period_is_awaiting_without_queries_or_zero_balance():
    since = datetime.now(UTC) + timedelta(days=5)
    session = Session()
    body = await report.build_economics_report(
        session, since=since, until=since + timedelta(days=2)
    )
    assert session.statements == []
    assert body["coverage"]["periodStatus"] == "awaiting_period"
    assert school(body)["costs"]["gatewayEstimatedUsd"] is None
    assert school(body)["credits"]["currentBalance"] is None


@pytest.mark.parametrize(
    "since,until,route",
    [
        (SINCE.replace(tzinfo=None), UNTIL, "all"),
        (UNTIL, SINCE, "all"),
        (SINCE, SINCE + timedelta(days=367), "all"),
        (SINCE, UNTIL, "garbage"),
    ],
)
async def test_invalid_period_or_route_is_rejected(since, until, route):
    with pytest.raises(ValueError):
        await report.build_economics_report(Session(), since=since, until=until, route=route)


@pytest.mark.integration
def test_real_sql_scopes_dedup_shared_preparation_and_excludes_synthetic_people(postgres):
    async def scenario():
        from nevo.db.models.account import School, User
        from nevo.db.models.ai_gateway import AiGatewayCall, AiPromptTemplate
        from nevo.db.models.content import ContentParseRun, Lesson
        from nevo.db.models.media_usage import media_usage_events
        from nevo.db.models.signal_event import LessonSession

        async with postgres.begin() as session:
            schools = [
                School(
                    name="Private school", school_code=uuid4().hex[:8], school_url_slug=uuid4().hex
                )
                for _ in range(2)
            ]
            session.add_all(schools)
            await session.flush()
            people = [
                User(
                    school_id=schools[0].id,
                    role="student",
                    auth_method="pin",
                    status="active",
                    synthetic=index == 5,
                )
                for index in range(6)
            ]
            people += [
                User(school_id=schools[1].id, role="student", auth_method="pin", status="active")
            ]
            session.add_all(people)
            await session.flush()
            lessons = [
                Lesson(
                    school_id=person.school_id,
                    created_by_user_id=person.id,
                    title="Private lesson",
                    source_type="text",
                    status="completed",
                )
                for person in people
            ]
            session.add_all(lessons)
            await session.flush()
            template = AiPromptTemplate(
                service="lesson_generation",
                name=uuid4().hex,
                version=1,
                system_template="Private",
                user_template="Private",
            )
            session.add(template)
            await session.flush()
            for index, person in enumerate(people):
                session.add(
                    LessonSession(
                        id=uuid4(),
                        student_id=person.id,
                        lesson_id=lessons[index].id,
                        started_at=SINCE + timedelta(hours=2),
                    )
                )
                await session.execute(
                    media_usage_events.insert().values(
                        id=uuid4(),
                        run_id=uuid4(),
                        occurred_at=SINCE + timedelta(hours=2),
                        completed_at=SINCE + timedelta(hours=2, seconds=1),
                        kind="provider_call",
                        medium="image",
                        provider="openai",
                        operation="image_generation",
                        status="succeeded",
                        usage={},
                        pricing={},
                        currency="USD",
                        estimated_cost=2,
                        lesson_id=lessons[index].id,
                        attempt=1,
                    )
                )
                session.add(
                    AiGatewayCall(
                        school_id=person.school_id,
                        requester_user_id=person.id,
                        prompt_template_id=template.id,
                        lesson_id=lessons[index].id,
                        service="lesson_generation",
                        priority=10,
                        provider="claude",
                        model="test",
                        status="succeeded",
                        latency_ms=100,
                        estimated_cost_usd=Decimal("0.1"),
                        created_at=SINCE + timedelta(hours=2),
                    )
                )
            session.add(
                AiGatewayCall(
                    school_id=schools[0].id,
                    requester_user_id=people[0].id,
                    student_id=people[5].id,
                    prompt_template_id=template.id,
                    service="lesson_generation",
                    priority=10,
                    provider="claude",
                    model="test",
                    status="succeeded",
                    latency_ms=100,
                    estimated_cost_usd=Decimal("999"),
                    created_at=SINCE + timedelta(hours=2),
                )
            )
            for _ in range(2):
                session.add(
                    ContentParseRun(
                        lesson_id=lessons[0].id,
                        requested_by_user_id=people[0].id,
                        status="completed",
                        source_type="text",
                        created_at=SINCE,
                        completed_at=SINCE + timedelta(hours=1),
                    )
                )
            key = "test:" + uuid4().hex
            for at in (SINCE - timedelta(days=1), SINCE + timedelta(days=1)):
                await session.execute(
                    media_usage_events.insert().values(
                        id=uuid4(),
                        run_id=uuid4(),
                        occurred_at=at,
                        completed_at=at + timedelta(seconds=1),
                        kind="provider_call",
                        medium="audio",
                        provider="yarngpt",
                        operation="job_read",
                        status="succeeded",
                        usage={"charged_credits": 88},
                        pricing={},
                        currency="NGN",
                        estimated_cost=0,
                        charge_key=key,
                        lesson_id=lessons[0].id,
                        attempt=1,
                    )
                )
            school_id = schools[0].id
            private_ids = [str(person.id) for person in people]
        async with postgres() as session:
            body = await report.build_economics_report(
                session, since=SINCE, until=UNTIL, route="school", school_id=school_id
            )
            absent = await report.build_economics_report(
                session, since=SINCE, until=UNTIL, route="school", school_id=uuid4()
            )
        scoped = school(body)
        assert scoped["costs"]["mediaEstimatedByCurrency"] == {"USD": "10.0000000000"}
        assert Decimal(scoped["costs"]["gatewayEstimatedUsd"]) == Decimal("0.5")
        assert scoped["costs"]["duplicateChargesExcluded"] == 1
        assert scoped["costs"]["denominators"] == {
            "preparedLessons": 1,
            "activeLearners": 5,
            "activeSchools": 1,
        }
        assert Decimal(scoped["costs"]["unitCosts"]["mediaPerActiveLearner"]["USD"]) == 2
        assert scoped["credits"]["observedChargedCredits"] is None
        assert school(absent)["costs"]["status"] == "no_evidence"
        encoded = json.dumps(body)
        assert "Private" not in encoded and all(value not in encoded for value in private_ids)

    asyncio.run(scenario())
