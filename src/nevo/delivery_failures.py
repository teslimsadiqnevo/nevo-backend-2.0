"""Clear an activation delivery failure once its resend goes out (S53).

Activation keeps each invitation or consent request it could not send on the
school's onboarding record, so the admin still sees them after a reload. A
Resend that works has to take its entry off, or the warning outlives the fix.
"""

from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

FailureKind = Literal["teacher_invitation", "parent_request"]

#: One statement, no lock taken first: activation holds the onboarding row
#: while it queues these very requests, and an UPDATE only waits on a locked
#: row that matches, which during activation this entry never does.
_CLEAR = text(
    """
    UPDATE school_onboardings
    SET delivery_failures = (
        SELECT coalesce(jsonb_agg(item), '[]'::jsonb)
        FROM jsonb_array_elements(delivery_failures) AS item
        WHERE NOT (item->>'kind' = :kind AND item->>'userId' = :user_id)
    )
    WHERE school_id = :school_id
      AND delivery_failures @> jsonb_build_array(
          jsonb_build_object('kind', CAST(:kind AS text), 'userId', CAST(:user_id AS text))
      )
    """
)


async def clear_delivery_failure(
    session: AsyncSession, school_id: UUID, *, kind: FailureKind, user_id: UUID
) -> bool:
    """Drop the entry for ``user_id`` of ``kind``. True when one was dropped."""

    result = await session.execute(
        _CLEAR, {"kind": kind, "user_id": str(user_id), "school_id": school_id}
    )
    return bool(getattr(result, "rowcount", 0))
