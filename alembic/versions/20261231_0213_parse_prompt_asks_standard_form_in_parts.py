# ruff: noqa: RUF001
"""The parse prompt asks for a standard-form answer in parts (S220).

The learner's keypad types digits, so 3.01 x 10^23 is asked for as the number
in front and then the power of ten. Lessons prepared from now on only.

Revision ID: 20261231_0213
Revises: 20261231_0212
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261231_0213"
down_revision: str | Sequence[str] | None = "20261231_0212"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "content_parse.default"
ADDITION = """
 The learner types digits only. When a calculation step's answer is in
 standard form, such as 3.01 x 10^23, ask for it as two numeric steps: the
 number in front, answered 3.01, then the power of ten, answered 23. Never
 give a step an answer such as 3.01e23 or 3.01 x 10^23. The calculation's own
 answer is still written in full, as the text 3.01 × 10²³. A prompt or hint
 never contains its own step's answer.
"""


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO ai_prompt_templates (
            service, name, version, system_template, user_template,
            required_variables, active
        )
        SELECT service, name, version + 1, system_template || $tpl${ADDITION}$tpl$,
               user_template, required_variables, false
        FROM ai_prompt_templates
        WHERE name = '{NAME}'
          AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = '{NAME}')
        """
    )
    op.execute(f"UPDATE ai_prompt_templates SET active = false WHERE name = '{NAME}'")
    op.execute(
        f"""
        UPDATE ai_prompt_templates SET active = true
        WHERE name = '{NAME}'
          AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = '{NAME}')
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DELETE FROM ai_prompt_templates
        WHERE name = '{NAME}'
          AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = '{NAME}')
        """
    )
    op.execute(
        f"""
        UPDATE ai_prompt_templates SET active = true
        WHERE name = '{NAME}'
          AND version = (SELECT max(version) FROM ai_prompt_templates WHERE name = '{NAME}')
        """
    )
