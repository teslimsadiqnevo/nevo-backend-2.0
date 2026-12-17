"""The upload time estimate: learned from past uploads, never a negative countdown."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from nevo.content_parsing import upload_eta
from nevo.content_parsing.upload_eta import _Past

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _job(*, filename="notes.pdf", status="processing", stage="receiving_file", ago=0, times=None):
    started = NOW - timedelta(seconds=ago)
    return SimpleNamespace(
        filename=filename,
        status=status,
        stage=stage,
        created_at=started,
        stage_times=times if times is not None else {"started": started.isoformat()},
    )


def _with_history(monkeypatch, past):
    async def history(session):
        return past

    monkeypatch.setattr(upload_eta, "_history", history)


def _estimate(job):
    return asyncio.run(upload_eta.estimate(None, job, now=NOW))


def test_kinds_are_read_from_the_file_name():
    assert upload_eta.kind_of("Week 3.PDF") == "pdf"
    assert upload_eta.kind_of("essay.doc") == "docx"
    assert upload_eta.kind_of("pasted.txt") == "text"
    assert upload_eta.kind_of("photo.jpeg") == "other"
    assert upload_eta.kind_of("no-extension") == "other"


def test_with_no_history_it_says_three_minutes_and_counts_down(monkeypatch):
    _with_history(monkeypatch, [])
    fresh = _estimate(_job())
    assert (fresh.total_seconds, fresh.seconds_remaining, fresh.based_on) == (180, 180, 0)
    assert fresh.same_kind is False and fresh.as_response()["sameKind"] is False
    later = _estimate(_job(ago=60))
    assert later.seconds_remaining == 120 and not later.running_long


def test_it_learns_the_kind_at_the_75th_percentile(monkeypatch):
    pdfs = [_Past("pdf", seconds, {}) for seconds in (60, 90, 100, 120, 200, 400)]
    _with_history(monkeypatch, [*pdfs, *[_Past("text", 30, {}) for _ in range(5)]])
    estimate = _estimate(_job())
    assert estimate.total_seconds == 200  # 75% of past PDFs finished inside this
    assert estimate.based_on == 6
    assert estimate.same_kind is True


def test_a_kind_with_too_few_uploads_learns_from_every_kind(monkeypatch):
    _with_history(monkeypatch, [_Past("docx", 900, {}), *[_Past("pdf", 100, {}) for _ in range(5)]])
    estimate = _estimate(_job(filename="essay.docx"))
    assert estimate.based_on == 6 and estimate.total_seconds == 100
    # Pooled from every kind: not a figure for this kind (ME-K40).
    assert estimate.same_kind is False


def test_past_the_estimate_it_runs_long_at_zero_never_below(monkeypatch):
    _with_history(monkeypatch, [])
    late = _estimate(_job(ago=400))
    assert late.seconds_remaining == 0 and late.running_long


def test_the_stage_reached_sharpens_what_is_left(monkeypatch):
    past = [_Past("pdf", 300, {"preparing_adaptations": 40}) for _ in range(5)]
    _with_history(monkeypatch, past)
    began = NOW - timedelta(seconds=250)
    job = _job(
        stage="preparing_adaptations",
        ago=250,
        times={
            "started": began.isoformat(),
            "preparing_adaptations": (NOW - timedelta(seconds=10)).isoformat(),
        },
    )
    estimate = _estimate(job)
    # Past PDFs were 40 seconds from this stage to ready; this one is 10 in.
    assert estimate.seconds_remaining == 30
    assert estimate.total_seconds == 300


def test_a_finished_upload_has_no_estimate(monkeypatch):
    _with_history(monkeypatch, [])
    for status in ("ready", "confirmed", "completed", "failed"):
        assert _estimate(_job(status=status)) is None


def test_a_re_read_starts_the_clock_again():
    job = _job(ago=5000)
    upload_eta.start_run(job, now=NOW)
    assert upload_eta.started_at(job) == NOW
    upload_eta.note_stage(job, "reading_document", now=NOW + timedelta(seconds=5))
    upload_eta.note_stage(job, "reading_document", now=NOW + timedelta(seconds=50))
    assert job.stage_times["reading_document"] == (NOW + timedelta(seconds=5)).isoformat()


@pytest.mark.parametrize("value", [None, 5, "not a time"])
def test_a_bad_stored_time_falls_back_to_when_the_upload_was_made(value):
    job = _job(ago=30, times={"started": value})
    assert upload_eta.started_at(job) == job.created_at


def test_each_stage_runs_until_the_next_one_begins():
    times = {
        "started": NOW.isoformat(),
        "receiving_file": NOW.isoformat(),
        "reading_document": (NOW + timedelta(seconds=4)).isoformat(),
        "preparing_adaptations": (NOW + timedelta(seconds=94)).isoformat(),
        upload_eta.ESTIMATE_KEY: 180,
    }
    assert upload_eta.stage_seconds(times, NOW + timedelta(seconds=100)) == {
        "receiving_file": 4.0,
        "reading_document": 90.0,
        "preparing_adaptations": 6.0,
    }
