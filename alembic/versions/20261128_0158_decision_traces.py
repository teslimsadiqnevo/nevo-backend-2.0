"""The decision trace: what the engine decided and what it decided on.

The /me scenario harness (28 Nov 2026, section 2). One row per decision at
three points: a lesson's start (next_work: concept, level, prerequisites),
a lesson's preparation (mechanism per block) and a mid-lesson adaptation.
Each names the signals used and the signals there was no data for.

Internal: no route serves it. Rows go with their learner or lesson.

0158, 28 November 2026.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261128_0158"
down_revision = "20261128_0157"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "decision_traces",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column(
            "learner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column(
            "lesson_id", sa.Uuid(), sa.ForeignKey("lessons.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("decided", postgresql.JSONB(), nullable=False),
        sa.Column(
            "signals_used",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "signals_missing",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('lesson_start', 'lesson_prepared', 'adaptation')", name="kind_known"
        ),
    )
    op.create_index(
        "ix_decision_traces_learner_created", "decision_traces", ["learner_id", "created_at"]
    )
    op.create_index(
        "ix_decision_traces_lesson_created", "decision_traces", ["lesson_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("decision_traces")
