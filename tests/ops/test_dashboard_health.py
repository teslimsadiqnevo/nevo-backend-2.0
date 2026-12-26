from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from nevo.ops.dashboard import pages
from nevo.ops.dashboard.diagnostics import snapshot
from nevo.ops.dashboard.shell import Period

PERIOD = Period(date(2026, 12, 1), date(2026, 12, 17))


def evidence(*, status="failed", http_status=401, count=20, age=0):
    return {
        "state": "available",
        "latest": [
            {
                "medium": "audio",
                "status": status,
                "completed_at": datetime.now(UTC) - timedelta(hours=age),
                "error_type": "AudioGenerationError" if status == "failed" else None,
                "provider_http_status": http_status,
            }
        ],
        "recent": [
            {
                "medium": "audio",
                "provider": "yarngpt",
                "operation": "synthesis",
                "status": "http_error",
                "http_status": http_status,
                "count": count,
            }
        ],
        "queue": [],
    }


def test_expected_credit_exhaustion_does_not_trigger_an_incident():
    page = pages.health(
        {"status": "ok", "lessonAudioLastCall": "unknown"}, PERIOD, evidence(http_status=402)
    )
    attention = page.split('data-view="attention"')[1].split('id="services"')[0]
    assert "last run failed" not in attention
    assert "No flagged checks" in page
    assert "Expected limit" in page
    assert "Expected free-tier credit exhaustion" in page


def test_actual_failure_threshold_and_freshness_are_honest():
    page = pages.health({"lessonAudioLastCall": "unknown"}, PERIOD, evidence())
    assert "Action required" in page
    assert "20 unexpected failures in 20 calls" in page
    assert "Key refused (401)" in page
    assert "Shared ledger; last completed generation run" in page
    stale = pages.health({}, PERIOD, evidence(status="succeeded", age=25, count=0))
    assert "Stale evidence" in stale
    assert 'class="status healthy"' not in stale
    # A small sample stays visible without crossing the alert threshold.
    small = pages.health({}, PERIOD, evidence(status="succeeded", count=9))
    assert "9 unexpected failures in 9 calls" not in small
    assert "Review failures" in small


def test_configuration_is_not_a_successful_probe_and_values_are_escaped():
    page = pages.health(
        {
            "ai": "configured",
            "paymentsMode": "test",
            "schema": "unreachable",
            "commit": "<script>secret</script>",
            "databaseHost": "<img>",
        },
        PERIOD,
    )
    assert "Configured" in page and "no provider request sent" in page
    assert "Test mode" in page and "Unreachable" in page
    assert "&lt;script&gt;secret&lt;/script&gt;" in page and "<script>" not in page
    assert "&lt;img&gt;" in page
    assert "Shared worker evidence unavailable" in page
    assert "Unknown" in page


def test_old_queue_and_expired_leases_have_next_steps():
    data = evidence(status="succeeded", count=0)
    data["queue"] = [
        {
            "kind": "image",
            "status": "queued",
            "count": 5,
            "oldest": datetime.now(UTC) - timedelta(minutes=20),
            "expired": 0,
        },
        {
            "kind": "audio",
            "status": "processing",
            "count": 1,
            "oldest": datetime.now(UTC),
            "expired": 1,
        },
    ]
    page = pages.health(
        {"storageMatchesDatabase": "false", "storageIsExpectedProject": "true"}, PERIOD, data
    )
    assert "Image queue needs inspection" in page and "Audio queue needs inspection" in page
    assert "Storage project mismatch" not in page
    assert "Separate database and storage providers can intentionally differ" in page


async def test_shared_evidence_fails_closed_without_leaking_connection_secrets():
    assert (await snapshot(None))["state"] == "unknown"
    engine = MagicMock()
    engine.connect.return_value.__aenter__ = AsyncMock(side_effect=RuntimeError("password=secret"))
    result = await snapshot(engine)
    assert result == {"state": "unavailable", "error": "RuntimeError"}


def test_health_prioritises_three_checks_and_retains_the_complete_alert_list():
    body = pages.health(
        {
            "status": "failing",
            "schema": "unreachable",
            "ai": "missing",
            "email": "missing",
            "media": "missing",
        },
        PERIOD,
        evidence(),
    )
    import re

    count = int(re.search(r"Showing 3 of (\d+) flagged checks", body).group(1))
    assert count > 3
    section = body.split('data-view="attention"')[1].split('id="services"')[0]
    lists = re.findall(r'<ul class="attention-list">(.*?)</ul>', section, re.S)
    assert len(lists) == 2
    assert lists[0].count("<li>") == 3
    assert lists[1].count("<li>") == count
    assert f"All {count} flagged checks" in section
    assert 'data-ui-dialog="drawer"' in section
    assert 'data-view="services"' in body and 'data-view="guide"' in body


def test_critical_service_groups_open_even_when_earlier_groups_are_absent():
    import re

    body = pages.health({"ai": "configured", "deferredMediaWorker": "failing"}, PERIOD, evidence())
    groups = re.findall(r'<details class="detail-card"([^>]*)><summary>(.*?)</summary>', body, re.S)
    workers = next(attributes for attributes, title in groups if "Workers" in title)
    assert "open" in workers
