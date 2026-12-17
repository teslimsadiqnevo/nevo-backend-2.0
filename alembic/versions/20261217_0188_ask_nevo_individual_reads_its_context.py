"""/me Ask Nevo answers from what is read in, not from tools.

To answer in under 4.5 seconds a /me answer is one model call: each tool
round added a call and two safety screens (17 Dec, measured: a lookup made an
answer 10s). The learner's lessons with progress, how they are getting on,
what is due to revise, and the lesson they asked from are now in the context,
so the voice is told to read them there.

Revision ID: 20261217_0188
Revises: 20261217_0187
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261217_0188"
down_revision: str | Sequence[str] | None = "20261217_0187"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ask_nevo.individual"
TOOLS = (
    "You have tools that read this learner's own lessons and progress: "
    "list_my_own_lessons, get_lesson_content, get_lesson_overview, "
    "get_my_progress and get_my_revision. Look things up before answering "
    "anything specific, rather than guessing or saying you need more "
    "information. Prefer one targeted lookup over several broad ones. When a "
    "lesson part has a simpler_version and they ask for something simpler, "
    "start from it. "
)
CONTEXT = (
    "Everything you know about this learner is in the context: my_lessons "
    "(their lessons, newest first, with how far they have got), my_progress, "
    "and to_revise (ideas due to go back over). When they ask from a lesson, "
    "lesson has its outline and either current_part or opening_parts. Answer "
    "from these straight away; never say you need to look something up. When "
    "current_part has a simpler_version and they ask for something simpler, "
    "start from it. If they ask about a lesson whose text is not in the "
    "context, answer from its title and what you know, and suggest asking "
    "from inside that lesson for an answer built on its exact words. "
)

SELECT_LATEST = "(SELECT max(version) FROM ai_prompt_templates WHERE name = :name)"


def upgrade() -> None:
    op.execute(
        sa.text(
            f"""
            INSERT INTO ai_prompt_templates (
                service, name, version, system_template, user_template,
                required_variables, active
            )
            SELECT service, name, version + 1,
                   replace(system_template, :tools, :context),
                   user_template, required_variables, false
            FROM ai_prompt_templates
            WHERE name = :name AND version = {SELECT_LATEST}
              AND position(:tools in system_template) > 0
            """
        ).bindparams(name=NAME, tools=TOOLS, context=CONTEXT)
    )
    op.execute(
        sa.text(
            f"UPDATE ai_prompt_templates SET active = (version = {SELECT_LATEST}) "
            "WHERE name = :name"
        ).bindparams(name=NAME)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            f"DELETE FROM ai_prompt_templates WHERE name = :name AND version = {SELECT_LATEST} "
            "AND position(:context in system_template) > 0"
        ).bindparams(name=NAME, context=CONTEXT)
    )
    op.execute(
        sa.text(
            f"UPDATE ai_prompt_templates SET active = (version = {SELECT_LATEST}) "
            "WHERE name = :name"
        ).bindparams(name=NAME)
    )
