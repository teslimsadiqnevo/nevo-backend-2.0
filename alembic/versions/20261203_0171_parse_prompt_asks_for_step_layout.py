"""The parse prompt asks for each calculation step's layout (S50).

CalculationStep.layout has been on the lesson read since 1 Dec, but the
prompt never asked for it, so every layout was derived after the fact
(lesson_contracts.step_layout). The parser already keeps a layout the model
names when it is one of the five; this tells the model what they are. A step
it leaves without one is still derived. Lessons prepared from now on only.

0171, 3 December 2026.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261203_0171"
down_revision: str | Sequence[str] | None = "20261203_0170"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "content_parse.default"
ADDITION = """
 Every calculation step also carries layout: how that step's working is set
 out, exactly one of table, vertical, equation, grid or formula. vertical is
 column working, as for adding or taking away numbers of two or more digits;
 formula is a rule with letters, such as I = PRT / 100, being filled in;
 table is working in rows and columns, such as place value; grid is working
 on an array of rows and columns; equation is one line of working. Set it
 out the way the source does where the source shows the working.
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
