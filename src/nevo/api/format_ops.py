"""The three numbers behind a learner's default format, moved without a deploy.

Lydia, 23 Dec: nobody has the data to argue about them yet, and when a term of
real use does, moving them must not wait on a release. Behind the ops login
like the media report. JSON only, so a page on another site cannot post it.
"""

from datetime import datetime
from typing import Self

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nevo.api.casing import CAMEL_CONFIG
from nevo.api.dependencies import DatabaseSession
from nevo.api.media_ops import ops_access
from nevo.api.response_models import CamelResponse
from nevo.db.models.engine_setting import EngineSetting
from nevo.intelligence.format_memory import SETTINGS_KEY, current_thresholds

router = APIRouter(
    prefix="/api/ops/format-thresholds",
    tags=["intelligence"],
    dependencies=[Depends(ops_access)],
)


class FormatThresholds(BaseModel):
    model_config = ConfigDict(**{**CAMEL_CONFIG, "extra": "forbid"})

    min_answers: int = Field(
        ge=3, le=100, description="Evidence a format needs before it is compared."
    )
    margin_points: int = Field(
        ge=1, le=100, description="How many percentage points better another format must do."
    )
    recent_answers: int = Field(
        ge=3, le=500, description="The latest evidence per format that counts."
    )

    @model_validator(mode="after")
    def reachable(self) -> Self:
        if self.recent_answers < self.min_answers:
            raise ValueError("recentAnswers must be at least minAnswers, or no format ever counts")
        return self


class FormatThresholdsWrite(FormatThresholds):
    reason: str = Field(min_length=3, max_length=300)


class ThresholdChange(CamelResponse):
    value: dict[str, int]
    reason: str
    created_at: datetime


class FormatThresholdsRead(CamelResponse):
    current: FormatThresholds
    #: Newest first. Empty means the numbers have never been moved.
    changes: list[ThresholdChange]


async def _read(session: AsyncSession) -> FormatThresholdsRead:
    now = await current_thresholds(session)
    rows = await session.scalars(
        select(EngineSetting)
        .where(EngineSetting.key == SETTINGS_KEY)
        .order_by(EngineSetting.id.desc())
        .limit(50)
    )
    return FormatThresholdsRead(
        current=FormatThresholds(
            min_answers=now.min_answers,
            margin_points=now.margin_points,
            recent_answers=now.recent_answers,
        ),
        changes=[
            ThresholdChange.model_validate(
                {"value": row.value, "reason": row.reason, "createdAt": row.created_at}
            )
            for row in rows
        ],
    )


@router.get("", response_model=FormatThresholdsRead)
async def read_format_thresholds(session: DatabaseSession) -> FormatThresholdsRead:
    return await _read(session)


@router.put("", response_model=FormatThresholdsRead)
async def move_format_thresholds(
    payload: FormatThresholdsWrite, session: DatabaseSession
) -> FormatThresholdsRead:
    """In force from the next lesson anyone starts. A lesson already open keeps
    the format it opened in."""
    session.add(
        EngineSetting(
            key=SETTINGS_KEY,
            value=payload.model_dump(by_alias=True, exclude={"reason"}),
            reason=payload.reason,
        )
    )
    await session.commit()
    return await _read(session)
