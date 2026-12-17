"""How long an upload still has to go, learned from the uploads before it.

A learner waiting on a lesson sees a time rather than a spinner. The time is
not a model of the document: with the uploads we have, page count did not
predict duration (a 22-page PDF finished before a short Word file). It is
what real uploads of the same kind have taken, refined by the stage the
upload has reached:

- Total: how long uploads of this kind took from start to ready, at the
  75th percentile, so most finish inside the time shown rather than after it.
- Once an upload is in a stage that past uploads recorded (stage_times), the
  remaining time is what they took from that stage to ready, less the time
  this one has already spent in it.
- An upload past its estimate is ``runningLong`` with 0 seconds left, never a
  negative or frozen countdown: the screen says it is nearly there.

Fewer than MIN_SAMPLES uploads of a kind falls back to every kind, then to
DEFAULT_SECONDS. Seeded and test accounts are not history. The history is
read at most once every CACHE_SECONDS per process, not on every poll.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.account import User
from nevo.db.models.product import UploadJob

#: Real uploads look back this far; the pipeline changes, old timings go stale.
HISTORY = timedelta(days=60)
HISTORY_LIMIT = 500
MIN_SAMPLES = 5
#: The 30 real uploads to 16 Dec had a median of 2 minutes and 80% inside
#: 3.5; this is used until a kind has MIN_SAMPLES of its own.
DEFAULT_SECONDS = 180
#: The worker gives up at 20 minutes, so no estimate is longer.
MAX_SECONDS = 20 * 60
MIN_SECONDS = 15
PERCENTILE = 0.75
CACHE_SECONDS = 600
NOT_HISTORY = ("%@seed.nevo.example", "%@nevolearning-tests.com")
KINDS = {"pdf": "pdf", "docx": "docx", "doc": "docx", "txt": "text", "md": "text"}


def kind_of(filename: str) -> str:
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return KINDS.get(extension, "other")


def started_at(job: UploadJob) -> datetime:
    """When this run began: a page re-read starts the clock again."""

    return _when((job.stage_times or {}).get("started")) or job.created_at


@dataclass(frozen=True)
class _Past:
    kind: str
    total: float
    #: Seconds from each recorded stage's start to ready.
    from_stage: dict[str, float]


@dataclass(frozen=True)
class TimeEstimate:
    total_seconds: int
    seconds_remaining: int
    running_long: bool
    #: How many past uploads the figure comes from; 0 means the default.
    based_on: int
    #: ME-K40, Lydia's L189: True only when the figure comes from uploads of
    #: this same kind. A pooled or default figure is False; screens show the
    #: time only when it is True.
    same_kind: bool = False

    def as_response(self) -> dict[str, Any]:
        return {
            "totalSeconds": self.total_seconds,
            "secondsRemaining": self.seconds_remaining,
            "runningLong": self.running_long,
            "basedOn": self.based_on,
            "sameKind": self.same_kind,
        }


_cache: dict[str, Any] = {"at": -math.inf, "past": []}


async def _history(session: AsyncSession) -> list[_Past]:
    if time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return list(_cache["past"])
    rows = await session.scalars(
        select(UploadJob)
        .join(User, User.id == UploadJob.requested_by_id)
        .where(
            UploadJob.completed_at.is_not(None),
            UploadJob.status.in_(("ready", "confirmed", "completed")),
            UploadJob.created_at >= datetime.now(UTC) - HISTORY,
            *(not_(User.email.like(pattern)) for pattern in NOT_HISTORY),
        )
        .order_by(UploadJob.created_at.desc())
        .limit(HISTORY_LIMIT)
    )
    past = []
    for job in rows:
        assert job.completed_at is not None
        total = (job.completed_at - started_at(job)).total_seconds()
        if not 0 < total <= MAX_SECONDS:
            continue
        from_stage = {}
        for stage, value in (job.stage_times or {}).items():
            began = _when(value)
            if stage != "started" and began is not None:
                from_stage[stage] = max(0.0, (job.completed_at - began).total_seconds())
        past.append(_Past(kind_of(job.filename), total, from_stage))
    _cache.update(at=time.monotonic(), past=past)
    return past


def _percentile(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(PERCENTILE * len(ordered)) - 1)]


def _clamp(seconds: float) -> int:
    return int(min(MAX_SECONDS, max(MIN_SECONDS, round(seconds))))


async def estimate(
    session: AsyncSession, job: UploadJob, *, now: datetime | None = None
) -> TimeEstimate | None:
    """The estimate for an upload still being prepared; None once it is not."""

    if job.status not in {"pending", "processing"}:
        return None
    now = now or datetime.now(UTC)
    past = await _history(session)
    kind = kind_of(job.filename)
    same = [item for item in past if item.kind == kind]
    pool = same if len(same) >= MIN_SAMPLES else past
    if len(pool) >= MIN_SAMPLES:
        total, based_on = _clamp(_percentile([item.total for item in pool])), len(pool)
    else:
        total, based_on = DEFAULT_SECONDS, 0
    elapsed = max(0.0, (now - started_at(job)).total_seconds())
    remaining = total - elapsed
    stage_began = _when((job.stage_times or {}).get(job.stage))
    if stage_began is not None:
        from_here = [item.from_stage[job.stage] for item in pool if job.stage in item.from_stage]
        if len(from_here) >= MIN_SAMPLES:
            in_stage = max(0.0, (now - stage_began).total_seconds())
            remaining = _percentile(from_here) - in_stage
            total = max(total, _clamp(elapsed + max(0.0, remaining)))
    left = max(0, round(remaining))
    return TimeEstimate(
        total_seconds=total,
        seconds_remaining=left,
        running_long=left == 0,
        based_on=based_on,
        same_kind=pool is same and based_on > 0,
    )


def note_stage(job: UploadJob, stage: str, *, now: datetime | None = None) -> None:
    """Record that this upload has reached ``stage``, once per run."""

    times = dict(job.stage_times or {})
    times.setdefault(stage, (now or datetime.now(UTC)).isoformat())
    job.stage_times = times


def start_run(job: UploadJob, *, now: datetime | None = None) -> None:
    """A new run of the upload (first upload, or a page re-read)."""

    moment = (now or datetime.now(UTC)).isoformat()
    job.stage_times = {"started": moment, job.stage: moment}


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


#: Where the upload response's estimate is kept on stage_times, for the timing
#: row. An int, so _when never reads it as a stage.
ESTIMATE_KEY = "estimatedSeconds"


def note_estimate(job: UploadJob, estimate: TimeEstimate | None) -> None:
    """Keep what the uploader was told, to set beside what happened."""

    if estimate is not None:
        job.stage_times = {**(job.stage_times or {}), ESTIMATE_KEY: estimate.total_seconds}


def stage_seconds(times: dict[str, Any], finished: datetime) -> dict[str, float]:
    """Seconds spent in each stage, from when each began to when the next did."""

    began = sorted(
        (moment, stage)
        for stage, value in times.items()
        if stage != "started" and (moment := _when(value)) is not None
    )
    ends = [moment for moment, _ in began[1:]] + [finished]
    return {
        stage: round(max(0.0, (end - moment).total_seconds()), 3)
        for (moment, stage), end in zip(began, ends, strict=True)
    }


async def record_timing(
    session: AsyncSession,
    job: UploadJob,
    *,
    outcome: str,
    source_bytes: int | None = None,
    now: datetime | None = None,
) -> None:
    """Keep this run's timing in upload_timings; the upload is overwritten next run."""

    from nevo.db.models.product import UploadTiming

    finished = now or datetime.now(UTC)
    began = started_at(job)
    email = await session.scalar(select(User.email).where(User.id == job.requested_by_id))
    structure = job.structure or {}
    estimated = (job.stage_times or {}).get(ESTIMATE_KEY)
    synthetic = email is not None and any(
        email.endswith(pattern.lstrip("%")) for pattern in NOT_HISTORY
    )
    pages = structure.get("pageTotal")
    segments = structure.get("segments")
    session.add(
        UploadTiming(
            upload_id=job.id,
            for_me=job.school_id is None,
            synthetic=synthetic,
            kind=kind_of(job.filename),
            outcome=outcome,
            run_number=max(1, job.parse_attempts or 1),
            started_at=began,
            finished_at=finished,
            total_seconds=round(max(0.0, (finished - began).total_seconds()), 3),
            stage_seconds=stage_seconds(job.stage_times or {}, finished),
            estimated_seconds=estimated if isinstance(estimated, int) else None,
            source_bytes=source_bytes,
            page_total=pages if isinstance(pages, int) else None,
            section_count=len(segments) if isinstance(segments, list) else None,
        )
    )
