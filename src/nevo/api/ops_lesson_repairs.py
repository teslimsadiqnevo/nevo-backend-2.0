"""Lesson repairs for the people running Nevo: the list, the page, and undo."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

from nevo.api.dependencies import DatabaseSession
from nevo.api.lesson_repairs import conflict
from nevo.api.media_ops import ViewPeriod, html, ops_access
from nevo.content_parsing import repair as repairs
from nevo.db.models.lesson_repair import LessonRepair
from nevo.ops.dashboard.lesson_repairs import render
from nevo.ops.lesson_repairs_report import build_lesson_repairs_report

router = APIRouter(tags=["operations"], dependencies=[Depends(ops_access)])


@router.get("/api/ops/lesson-repairs")
async def lesson_repairs_json(session: DatabaseSession, period: ViewPeriod) -> dict[str, Any]:
    return await build_lesson_repairs_report(session, first=period.first, last=period.last)


@router.get("/api/ops/media-usage/view/lesson-repairs", response_class=HTMLResponse)
async def lesson_repairs_html(session: DatabaseSession, period: ViewPeriod) -> HTMLResponse:
    data = await build_lesson_repairs_report(session, first=period.first, last=period.last)
    return html(render(data, period))


@router.post("/api/ops/lesson-repairs/{repair_id}/undo")
async def undo_lesson_repair(repair_id: UUID, session: DatabaseSession) -> dict[str, str]:
    """Put back what a repair replaced, on /me or in a school."""

    row = await session.get(LessonRepair, repair_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, detail={"code": "repair_not_found"})
    try:
        await repairs.undo(session, row, now=datetime.now(UTC))
    except repairs.RepairConflict as error:
        await session.rollback()
        raise conflict(str(error)) from error
    await session.commit()
    return {"repairId": str(repair_id), "status": "undone"}
