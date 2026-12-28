"""S12: every guardian sees a child's class and whether lessons are open."""

import uuid

import asyncpg

from nevo.consent.repositories import SqlAlchemyConsentRepository
from nevo.db.session import create_engine, create_session_factory
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)


async def test_the_second_guardian_sees_what_the_first_does() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        student_id = await create_user(
            connection, school_id=school_id, role="student", auth_method="pin"
        )
        class_id = await connection.fetchval(
            "INSERT INTO classes (school_id, name, normalised_name, academic_session)"
            " VALUES ($1, 'Primary 5', 'primary 5', '2026/2027') RETURNING id",
            school_id,
        )
        await connection.execute(
            "INSERT INTO student_class_enrollments (student_id, class_id) VALUES ($1, $2)",
            student_id,
            class_id,
        )
        guardians = []
        for name in ("Ngozi Okafor", "Ada Okoro"):
            parent_id = await create_user(
                connection,
                school_id=school_id,
                role="parent_guardian",
                auth_method="email_password",
            )
            await connection.execute(
                "INSERT INTO parent_links (school_id, student_id, parent_id, parent_name,"
                " parent_contact, contact_method, account_created)"
                " VALUES ($1, $2, $3, $4, $5, 'email', true)",
                school_id,
                student_id,
                parent_id,
                name,
                f"{uuid.uuid4().hex[:10]}@example.com",
            )
            guardians.append(parent_id)
        consent_id = await connection.fetchval(
            "INSERT INTO consent_records (subject_user_id, consent_type, status)"
            " VALUES ($1, 'data_processing', 'pending') RETURNING id",
            student_id,
        )
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    repository = SqlAlchemyConsentRepository(create_session_factory(engine))
    try:
        for parent_id in guardians:
            (child,) = await repository.children_for_parent(parent_id)
            assert child.class_names == ("Primary 5",)
            assert child.lessons_open is False

        connection = await asyncpg.connect(asyncpg_url())
        try:
            await connection.execute(
                "INSERT INTO consent_records (subject_user_id, consent_type, status)"
                " SELECT subject_user_id, 'cross_border_transfer', 'pending'"
                " FROM consent_records WHERE id = $1",
                consent_id,
            )
            confirm = (
                "UPDATE consent_records SET status = 'confirmed', confirmation_source = 'parent',"
                " confirmed_by_parent_id = $2, confirmed_via = 'digital', confirmed_at = now()"
                " WHERE subject_user_id ="
                " (SELECT subject_user_id FROM consent_records WHERE id = $1)"
                " AND consent_type = $3"
            )
            await connection.execute(confirm, consent_id, guardians[0], "data_processing")
            # Half the permission opens nothing (L241).
            (child,) = await repository.children_for_parent(guardians[0])
            assert child.lessons_open is False
            await connection.execute(confirm, consent_id, guardians[0], "cross_border_transfer")
        finally:
            await connection.close()

        for parent_id in guardians:
            (child,) = await repository.children_for_parent(parent_id)
            assert child.lessons_open is True
    finally:
        await engine.dispose()
