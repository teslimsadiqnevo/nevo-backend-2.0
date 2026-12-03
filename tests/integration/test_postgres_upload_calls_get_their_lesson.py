"""Lydia, 2 Dec: a first upload's calls and refusals name the lesson once saved.

The parse runs before its lesson is saved, so its model calls and safety
checks carry only the upload. Saving the lesson stamps its id on them, and
nothing belonging to another upload or already naming a lesson moves.
"""

import json
import uuid

import asyncpg

from nevo.content_parsing.repositories import _stamp_lesson_on_upload
from nevo.db.session import create_engine, create_session_factory
from tests.integration.test_postgres_parent_consent import (
    TEST_DATABASE_URL,
    asyncpg_url,
    create_school,
    create_user,
    pytestmark,  # noqa: F401 - the same integration marks and skip
)


async def _call(connection, *, user_id, template_id, upload_id, lesson_id=None):
    return await connection.fetchval(
        "INSERT INTO ai_gateway_calls (requester_user_id, prompt_template_id, service,"
        " priority, provider, model, status, latency_ms, upload_id, lesson_id)"
        " VALUES ($1, $2, 'lesson_generation', 1, 'gemini', 'm', 'succeeded', 1, $3, $4)"
        " RETURNING id",
        user_id,
        template_id,
        upload_id,
        lesson_id,
    )


async def _refusal(connection, *, upload_id):
    return await connection.fetchval(
        "INSERT INTO content_safety_events (phase, action, categories, policy_version, model,"
        " lesson_context)"
        " VALUES ('lesson_source', 'block', '[]'::jsonb, 'v2', 'm', $1::jsonb) RETURNING id",
        json.dumps({"subject": "Mathematics", "upload_id": str(upload_id), "lesson_id": None}),
    )


async def test_saving_the_lesson_names_it_on_its_uploads_calls_and_refusals() -> None:
    assert TEST_DATABASE_URL is not None
    connection = await asyncpg.connect(asyncpg_url())
    try:
        school_id = await create_school(connection)
        teacher_id = await create_user(
            connection, school_id=school_id, role="teacher", auth_method="email_password"
        )
        template_id = await connection.fetchval(
            "INSERT INTO ai_prompt_templates (service, name, version, system_template,"
            " user_template, required_variables)"
            " VALUES ('lesson_generation', $1, 1, 's', 'u', '[]'::jsonb) RETURNING id",
            f"stamp-test-{uuid.uuid4().hex[:8]}",
        )
        lesson_ids = []
        for title in ("Fractions", "Decimals"):
            lesson_ids.append(
                await connection.fetchval(
                    "INSERT INTO lessons (school_id, created_by_user_id, title, source_type)"
                    " VALUES ($1, $2, $3, 'pdf') RETURNING id",
                    school_id,
                    teacher_id,
                    title,
                )
            )
        lesson_id, earlier_lesson = lesson_ids
        upload_id, other_upload = uuid.uuid4(), uuid.uuid4()
        mine = await _call(
            connection, user_id=teacher_id, template_id=template_id, upload_id=upload_id
        )
        already = await _call(
            connection,
            user_id=teacher_id,
            template_id=template_id,
            upload_id=upload_id,
            lesson_id=earlier_lesson,
        )
        theirs = await _call(
            connection, user_id=teacher_id, template_id=template_id, upload_id=other_upload
        )
        my_refusal = await _refusal(connection, upload_id=upload_id)
        their_refusal = await _refusal(connection, upload_id=other_upload)
    finally:
        await connection.close()

    engine = create_engine(TEST_DATABASE_URL)
    try:
        async with create_session_factory(engine).begin() as session:
            await _stamp_lesson_on_upload(session, upload_id=upload_id, lesson_id=lesson_id)
    finally:
        await engine.dispose()

    connection = await asyncpg.connect(asyncpg_url())
    try:
        calls = dict(
            await connection.fetch(
                "SELECT id, lesson_id FROM ai_gateway_calls WHERE id = ANY($1)",
                [mine, already, theirs],
            )
        )
        assert calls == {mine: lesson_id, already: earlier_lesson, theirs: None}
        refusals = {
            row["id"]: json.loads(row["lesson_context"])
            for row in await connection.fetch(
                "SELECT id, lesson_context FROM content_safety_events WHERE id = ANY($1)",
                [my_refusal, their_refusal],
            )
        }
        assert refusals[my_refusal]["lesson_id"] == str(lesson_id)
        assert refusals[my_refusal]["subject"] == "Mathematics"
        assert refusals[their_refusal]["lesson_id"] is None
    finally:
        await connection.close()
