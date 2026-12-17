"""Read-only shared evidence for the ops page, including calls made by workers."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nevo.db.models.deferred_media import DeferredLessonMedia
from nevo.db.models.media_usage import media_usage_events as events


async def snapshot(engine: AsyncEngine | None) -> dict[str, Any]:
    if engine is None:
        return {"state": "unknown", "error": "Database engine unavailable"}
    try:
        async with asyncio.timeout(5):
            async with engine.connect() as connection:
                latest = []
                for medium in ("image", "audio"):
                    row = (
                        (
                            await connection.execute(
                                sa.select(
                                    events.c.medium,
                                    events.c.status,
                                    events.c.completed_at,
                                    events.c.error_type,
                                    events.c.run_id,
                                )
                                .where(
                                    events.c.kind == "generation",
                                    events.c.medium == medium,
                                    events.c.completed_at.is_not(None),
                                )
                                .order_by(events.c.completed_at.desc(), events.c.id.desc())
                                .limit(1)
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if row:
                        observation = dict(row)
                        observation["provider_http_status"] = await connection.scalar(
                            sa.select(events.c.http_status)
                            .where(
                                events.c.run_id == row["run_id"],
                                events.c.kind == "provider_call",
                                events.c.status == "http_error",
                            )
                            .order_by(events.c.occurred_at.desc(), events.c.id.desc())
                            .limit(1)
                        )
                        latest.append(observation)
                recent = (
                    (
                        await connection.execute(
                            sa.select(
                                events.c.medium,
                                events.c.provider,
                                events.c.operation,
                                events.c.status,
                                events.c.http_status,
                                sa.func.count().label("count"),
                            )
                            .where(
                                events.c.kind == "provider_call",
                                events.c.occurred_at >= datetime.now(UTC) - timedelta(hours=24),
                            )
                            .group_by(
                                events.c.medium,
                                events.c.provider,
                                events.c.operation,
                                events.c.status,
                                events.c.http_status,
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                job = DeferredLessonMedia
                queue = (
                    (
                        await connection.execute(
                            sa.select(
                                job.kind,
                                job.status,
                                sa.func.count().label("count"),
                                sa.func.min(job.created_at).label("oldest"),
                                sa.func.count()
                                .filter(
                                    job.status == "processing",
                                    sa.or_(
                                        job.lease_until < datetime.now(UTC),
                                        job.lease_until.is_(None),
                                    ),
                                )
                                .label("expired"),
                            ).group_by(job.kind, job.status)
                        )
                    )
                    .mappings()
                    .all()
                )
        return {
            "state": "available",
            "latest": latest,
            "recent": [dict(r) for r in recent],
            "queue": [dict(r) for r in queue],
        }
    except Exception as error:
        # Connection exceptions can contain passwords. Only expose the type.
        return {"state": "unavailable", "error": type(error).__name__}
