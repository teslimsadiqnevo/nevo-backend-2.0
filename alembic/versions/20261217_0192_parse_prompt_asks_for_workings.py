"""The parse prompt asks for workings, one line per step, and unsure boundaries.

S78: a table, vertical or grid step carries its working as data (headers,
rows and the asked cell; operands, operator and the place asked; row and
column headers, cells and the asked cell), and a short note in a child's
words. S130: a calculation or worked example with no step-by-step variant
keeps one line of working per line of its body, and a table stays a table.
S153: a section whose start or end in the source is unclear says so.
Lessons prepared from now on only.

0192, 17 December 2026.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261217_0192"
down_revision: str | Sequence[str] | None = "20261217_0191"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "content_parse.default"
ADDITION = """
 A calculation step whose layout is table, vertical or grid also carries
 working, the numbers that layout draws, so nothing has to be read back out
 of the equation text. For table: headers (the column names), rows (each a
 list of cells, one per header, with "?" in the cell the step asks for) and
 asked, the zero-based row and column of that cell. For vertical: operands
 (the numbers, top to bottom, as written), operator (+ or -) and askedPlace,
 the column the step asks about: thousands, hundreds, tens, ones, tenths or
 hundredths. For grid: rowHeaders and columnHeaders (the partitions, such as
 20 and 3 by 10 and 4), cells (each product, "?" where asked) and asked. A
 step may also carry note: a few words beside its line in a child's words,
 such as "take 3 from both sides".
 A calculation or worked_example section that has no step-by-step variant
 writes its body with each line of working on its own line, never run
 together into a paragraph; where the source sets working out as a table,
 the body keeps it as a table, one row per line with the cells separated by
 " | ".
 A section may carry uncertain_boundary: true when the source does not make
 clear where that section starts or ends. Leave it out otherwise; do not
 guess.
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
