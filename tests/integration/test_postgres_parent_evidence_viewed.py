"""S57: the learning-evidence read says when this parent last opened it.

D02b marks what is new since the parent's last visit, and nothing recorded
the visit. The read now answers the previous view (null the first time) and
records this one, per guardian and child.
"""

import os
import uuid
from datetime import datetime

import asyncpg
import pytest

from nevo.api.parents import parent_learning_evidence
from nevo.db.session import create_engine, create_session_factory
from tests.integration.test_postgres_parent_consent import (
    asyncpg_url,
    create_school,
    create_user,
)

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not TEST_DATABASE_URL,
        reason="TEST_DATABASE_URL is required for PostgreSQL integration tests",
    ),
]


class _LinkedChildren:
    async def require_linked_child(self, *, parent_id: uuid.UUID, student_id: uuid.UUID) -> None:
        del parent_id, student_id


async def test_last_viewed_is_the_previous_visit_and_each_read_records_one() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        child = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        parent = await create_user(
            connection, school_id=school_id, role="parent_guardian", auth_method="email_password"
        )
        await connection.execute(
            """
            INSERT INTO parent_links
                (school_id, student_id, parent_id, parent_name, parent_contact,
                 contact_method, account_created)
            VALUES ($1, $2, $3, 'Ada', $4, 'email', true)
            """,
            school_id,
            child,
            parent,
            f"viewed-{uuid.uuid4().hex[:10]}@example.com",
        )
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    sessions = create_session_factory(engine)
    service = _LinkedChildren()
    try:
        async with sessions() as session:
            first = await parent_learning_evidence(child, parent, session, service)  # type: ignore[arg-type]
        assert first.last_viewed_at is None

        async with sessions() as session:
            peek = await parent_learning_evidence(  # type: ignore[arg-type]
                child, parent, session, service, mark_viewed=False
            )
        assert isinstance(peek.last_viewed_at, datetime)

        async with sessions() as session:
            second = await parent_learning_evidence(child, parent, session, service)  # type: ignore[arg-type]
        # A peek does not move it.
        assert second.last_viewed_at == peek.last_viewed_at

        async with sessions() as session:
            third = await parent_learning_evidence(child, parent, session, service)  # type: ignore[arg-type]
        assert third.last_viewed_at is not None
        assert third.last_viewed_at > second.last_viewed_at
        assert "lastViewedAt" in third.model_dump(by_alias=True)
    finally:
        await engine.dispose()
