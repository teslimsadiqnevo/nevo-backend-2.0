"""S26: the rights log counts requests by status and filters on one."""

import uuid

import asyncpg

from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.db.session import create_engine, create_session_factory
from nevo.domain.consent.vocabulary import ParentRightType
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)


async def test_counts_by_status_and_a_status_filter() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        student_id = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        parent_id = await create_user(
            connection, school_id=school_id, role="parent_guardian", auth_method="email_password"
        )
        for status in ("open", "open", "resolved"):
            await connection.execute(
                "INSERT INTO parent_data_requests (student_id, parent_id, request_type, status)"
                " VALUES ($1, $2, $3, $4)",
                student_id,
                parent_id,
                ParentRightType.REQUEST_DATA.value,
                status,
            )
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    repository = SqlAlchemyConsentRepository(create_session_factory(engine))
    try:
        entries, total, counts = await repository.parent_rights_log(
            school_id=school_id, student_id=None, request_type=None, limit=20, offset=0
        )
        assert (len(entries), total, counts) == (3, 3, {"open": 2, "resolved": 1})

        entries, total, counts = await repository.parent_rights_log(
            school_id=school_id,
            student_id=None,
            request_type=None,
            limit=20,
            offset=0,
            status="open",
        )
        # The counts ignore the status filter, so the Overview reads all of
        # them from one call whichever page it shows.
        assert (len(entries), total, counts) == (2, 2, {"open": 2, "resolved": 1})

        _, total, counts = await repository.parent_rights_log(
            school_id=uuid.uuid4(), student_id=None, request_type=None, limit=20, offset=0
        )
        assert (total, counts) == (0, {})
    finally:
        await engine.dispose()
