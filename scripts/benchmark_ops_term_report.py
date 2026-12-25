"""Measure the integrated report on disposable local data, never production.

Set OPS_BENCHMARK_DATABASE_URL to an authorized local PostgreSQL database.
This creates and drops a separate benchmark database; the parent is not seeded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any
from uuid import uuid4

import asyncpg
from sqlalchemy import event, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from nevo.db.models.account import School, User
from nevo.db.models.billing import Invoice
from nevo.db.models.content import ContentParseRun, Lesson
from nevo.db.models.me import MePurchase
from nevo.db.models.media_usage import media_usage_events
from nevo.db.models.product import UploadTiming
from nevo.db.models.signal_event import LessonSession
from nevo.ops.dashboard.shell import Period
from nevo.ops.dashboard.term_report import markdown_report, render
from nevo.ops.term_report import build_term_report


def latency(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "samples": len(values),
        "medianMs": median(values) if values else None,
        "p95Ms": ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)] if values else None,
        "maxMs": max(values) if values else None,
    }


async def benchmark(parent: str, output: Path, learners: int) -> dict[str, Any]:
    url = make_url(parent)
    if url.host not in {"localhost", "127.0.0.1"} or not url.database:
        raise ValueError("An explicitly authorized local PostgreSQL parent is required")
    name = "nevo_term_benchmark_" + uuid4().hex
    admin = await asyncpg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    child = url.set(database=name, drivername="postgresql+asyncpg")
    engine = None
    probe_engine = None
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
        migration = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=os.environ | {"DATABASE_URL": child.render_as_string(hide_password=False)},
            capture_output=True,
        )
        if migration.returncode:
            raise RuntimeError("Disposable benchmark schema migration failed")
        engine = create_async_engine(child, pool_size=5, max_overflow=0)
        probe_engine = create_async_engine(child, pool_size=1, max_overflow=0)
        sessions = async_sessionmaker(engine)
        probes = async_sessionmaker(probe_engine)
        now = datetime.now(UTC)
        people = [uuid4() for _ in range(learners)]
        lessons = [uuid4() for _ in range(100)]
        schools = [uuid4() for _ in range(10)]
        async with sessions.begin() as session:
            await session.execute(
                insert(User),
                [
                    {
                        "id": person,
                        "role": "student",
                        "account_type": "individual",
                        "auth_method": "pin",
                        "first_name": "Benchmark",
                        "last_name": "Learner",
                        "status": "active",
                        "synthetic": False,
                        "created_at": now - timedelta(days=15),
                    }
                    for person in people
                ],
            )
            await session.execute(
                insert(School),
                [
                    {
                        "id": school,
                        "name": "Benchmark school",
                        "school_code": uuid4().hex[:8],
                        "school_url_slug": uuid4().hex,
                        "synthetic": False,
                    }
                    for school in schools
                ],
            )
            await session.execute(
                insert(Lesson),
                [
                    {
                        "id": lesson,
                        "created_by_user_id": people[i % learners],
                        "title": "Benchmark lesson",
                        "source_type": "text",
                        "status": "completed",
                    }
                    for i, lesson in enumerate(lessons)
                ],
            )
            await session.execute(
                insert(ContentParseRun),
                [
                    {
                        "id": uuid4(),
                        "lesson_id": lesson,
                        "requested_by_user_id": people[i % learners],
                        "source_type": "text",
                        "status": "completed",
                        "completed_at": now - timedelta(days=8),
                    }
                    for i, lesson in enumerate(lessons)
                ],
            )
            await session.execute(
                insert(LessonSession),
                [
                    {
                        "id": uuid4(),
                        "student_id": person,
                        "lesson_id": lessons[i % 100],
                        "session_type": "lesson",
                        "started_at": now - timedelta(days=5, hours=j),
                        "ended_at": now - timedelta(days=5, hours=j) + timedelta(minutes=10),
                        "completion_status": "completed",
                        "verified_complete_at": now
                        - timedelta(days=5, hours=j)
                        + timedelta(minutes=10),
                    }
                    for i, person in enumerate(people)
                    for j in range(10)
                ],
            )
            await session.execute(
                insert(MePurchase),
                [
                    {
                        "id": uuid4(),
                        "learner_id": person,
                        "tier_key": "monthly_12",
                        "amount_minor": 249900,
                        "currency": "NGN",
                        "reference": uuid4().hex,
                        "status": "success",
                        "test_mode": bool(i % 2),
                        "created_at": now - timedelta(days=10),
                        "paid_at": now - timedelta(days=9),
                        "period_start": now - timedelta(days=9),
                        "period_end": now + timedelta(days=20),
                    }
                    for i, person in enumerate(people)
                ],
            )
            await session.execute(
                insert(Invoice),
                [
                    {
                        "id": uuid4(),
                        "school_id": schools[i % 10],
                        "invoice_number": uuid4().hex,
                        "issued_at": (now - timedelta(days=12)).date(),
                        "amount": Decimal("1200"),
                        "currency": "NGN",
                        "status": "pending",
                        "due_at": (now - timedelta(days=1)).date(),
                        "pdf_url": "benchmark:no-document",
                    }
                    for i in range(100)
                ],
            )
            await session.execute(
                insert(UploadTiming),
                [
                    {
                        "id": uuid4(),
                        "for_me": True,
                        "synthetic": False,
                        "kind": "text",
                        "outcome": "ready",
                        "run_number": 1,
                        "started_at": now - timedelta(days=8),
                        "finished_at": now - timedelta(days=8) + timedelta(seconds=60),
                        "total_seconds": 60,
                    }
                    for _ in range(1000)
                ],
            )
            await session.execute(
                insert(media_usage_events),
                [
                    {
                        "id": uuid4(),
                        "run_id": uuid4(),
                        "occurred_at": now - timedelta(days=7),
                        "completed_at": now - timedelta(days=7) + timedelta(seconds=1),
                        "kind": "provider_call",
                        "medium": "image",
                        "provider": "openai",
                        "operation": "image_generation",
                        "attempt": 1,
                        "status": "succeeded",
                        "usage": {},
                        "pricing": {},
                        "currency": "USD",
                        "estimated_cost": Decimal("0.01"),
                        "charge_key": uuid4().hex,
                        "lesson_id": lessons[i % 100],
                    }
                    for i in range(2000)
                ],
            )

        async def probe() -> float:
            started = perf_counter()
            async with probes() as session:
                await session.scalar(select(User.id).limit(1))
            return (perf_counter() - started) * 1000

        for _ in range(5):
            await probe()
        baseline = [await probe() for _ in range(20)]
        query_count = [0]

        def count_query(*args: Any) -> None:
            query_count[0] += 1

        event.listen(engine.sync_engine, "before_cursor_execute", count_query)
        finished = asyncio.Event()
        during: list[float] = []

        async def concurrent_reads() -> None:
            while not finished.is_set() and len(during) < 500:
                during.append(await probe())
                await asyncio.sleep(0.005)

        reader = asyncio.create_task(concurrent_reads())
        period = Period((now - timedelta(days=29)).date(), now.date())
        started = perf_counter()
        try:
            async with sessions() as session:
                artifact = await build_term_report(session, period, route="all")
        finally:
            finished.set()
            await reader
        elapsed = perf_counter() - started
        if artifact["status"] != "sources_loaded":
            raise RuntimeError("Benchmark sources did not all load")
        artifact["validationDataset"] = {
            "generated": True,
            "description": "Generated local benchmark data, not production",
        }
        output.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(artifact, ensure_ascii=False, sort_keys=True, indent=2)
        html = render(artifact, period)
        (output / "sample-capture.json").write_text(serialized)
        (output / "sample-capture.html").write_text(html)
        (output / "sample-capture.md").write_text(markdown_report(artifact))
        result = {
            "recordedAt": now.isoformat(),
            "data": "generated local validation data, not production",
            "rows": {
                "learners": learners,
                "sessions": learners * 10,
                "purchases": learners,
                "lessons": 100,
                "invoices": 100,
                "mediaObservations": 2000,
                "uploadTimings": 1000,
            },
            "reportSeconds": elapsed,
            "reportQueryCount": query_count[0],
            "jsonBytes": len(serialized.encode()),
            "htmlBytes": len(html.encode()),
            "baselineRead": latency(baseline),
            "concurrentRead": latency(during),
            "limits": [
                "Local PostgreSQL only; not a production capacity or endpoint SLO test.",
                "Concurrent probes are basic database reads, not authenticated learner journeys.",
                "Sparse mastery/answer/retention histories; "
                "validate those separately before scale.",
            ],
        }
        (output / "benchmark.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
    finally:
        if engine is not None:
            await engine.dispose()
        if probe_engine is not None:
            await probe_engine.dispose()
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1", name
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--learners", type=int, default=1000, choices=range(100, 1901))
    args = parser.parse_args()
    parent_url = os.environ.get("OPS_BENCHMARK_DATABASE_URL", "")
    if not parent_url:
        parser.error("Set OPS_BENCHMARK_DATABASE_URL to an authorized local database")
    print(json.dumps(asyncio.run(benchmark(parent_url, args.output, args.learners)), indent=2))
