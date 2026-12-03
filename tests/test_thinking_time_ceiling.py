"""Past ten minutes an answer's time counts as away, not thinking (Lydia, 2 Dec)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from nevo.intelligence.away_time import THINKING_TIME_CEILING, active_response_ms

AT = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def _sitting() -> SimpleNamespace:
    observed = (AT - timedelta(hours=2)).isoformat()
    return SimpleNamespace(delivery_state={"attention": {"observedAt": observed}})


def test_ten_minutes_is_still_thinking() -> None:
    ceiling_ms = int(THINKING_TIME_CEILING.total_seconds() * 1000)
    assert active_response_ms(_sitting(), ceiling_ms, at=AT, segment_id=None) == ceiling_ms


def test_longer_counts_as_away() -> None:
    # A killed app sends no away event: an hour must not read as thought.
    hour_ms = 60 * 60 * 1000
    assert active_response_ms(_sitting(), hour_ms, at=AT, segment_id=None) is None
