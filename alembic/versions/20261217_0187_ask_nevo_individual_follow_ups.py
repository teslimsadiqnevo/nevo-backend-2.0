"""/me Ask Nevo: "explain that more simply" means the last answer, not a question back.

Tried live on 17 Dec: after a two-line summary of a lesson, "Explain that
more simply" got a list of parts to choose from instead of a simpler
summary, though the conversation so far was in the context. A follow-up that
names no part refers to what was just said; asking which part is a wasted
question off a plan's allowance.

Revision ID: 20261217_0187
Revises: 20261216_0186
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261217_0187"
down_revision: str | Sequence[str] | None = "20261216_0186"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ask_nevo.individual"
RULE = (
    " When they ask you to simplify, expand or explain again without naming a "
    "part, do it to your own previous answer straight away; never reply by "
    "asking which part they mean. Ask a question back only when there is no "
    "earlier answer and nothing in the context to go on."
)


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO ai_prompt_templates (
                service, name, version, system_template, user_template,
                required_variables, active
            )
            SELECT service, name, version + 1, system_template || :rule,
                   user_template, required_variables, false
            FROM ai_prompt_templates
            WHERE name = :name
              AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = :name)
            """
        ).bindparams(name=NAME, rule=RULE)
    )
    op.execute(
        sa.text(
            """
            UPDATE ai_prompt_templates
               SET active = (version = (
                   SELECT max(version) FROM ai_prompt_templates WHERE name = :name))
             WHERE name = :name
            """
        ).bindparams(name=NAME)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            DELETE FROM ai_prompt_templates
            WHERE name = :name
              AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = :name)
            """
        ).bindparams(name=NAME)
    )
    op.execute(
        sa.text(
            """
            UPDATE ai_prompt_templates
               SET active = (version = (
                   SELECT max(version) FROM ai_prompt_templates WHERE name = :name))
             WHERE name = :name
            """
        ).bindparams(name=NAME)
    )
