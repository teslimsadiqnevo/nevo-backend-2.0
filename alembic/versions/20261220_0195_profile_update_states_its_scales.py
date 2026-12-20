"""The profile update prompt says what each number means.

It never gave attention_span a unit. Every stored value is a rating from 1 to
5, while the break rules read it as minutes, so a learner rated 3 was due a
break after five. The rating stands and the engine now converts it
(nevo.intelligence.learner_state); this tells the model so in words.

0195, 20 December 2026.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261220_0195"
down_revision: str | Sequence[str] | None = "20261219_0194"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "profile_update.default"
ADDITION = """
 Every value is a whole number from 1 to 5, where 3 is the middle.
 working_memory_capacity: 1 loses track of two or three things held at once,
 5 holds many. attention_span: 1 tires or drifts within a few minutes, 5
 stays with a whole lesson; it is a rating and never a number of minutes.
 processing_speed: 1 needs much longer than the work suggests, 5 is quick.
 cognitive_load_threshold: 1 is overloaded by a little new material at once,
 5 manages a lot. performance_sensitivity: 1 is untroubled by a wrong answer,
 5 is strongly put off by one. Use confidence low when one lesson is thin
 evidence for a value.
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
