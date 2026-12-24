"""Observed mastery updates, retained independently of mutable lesson content.

An additive, empty ledger: historical answers are not backfilled as if their
before/after states had been observed. The answer and evidence commit together.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261223_0198"
down_revision: str | Sequence[str] | None = "20261223_0197"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mastery_transition_evidence",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "student_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("attempt_id", sa.Uuid, nullable=False, unique=True),
        sa.Column("lesson_id", sa.Uuid, nullable=False),
        sa.Column("session_id", sa.Uuid, nullable=False),
        sa.Column("concept_id", sa.Uuid, nullable=False),
        sa.Column("segment_id", sa.Uuid),
        sa.Column("question_id", sa.String(160), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("route", sa.String(16), nullable=False),
        sa.Column("school_id", sa.Uuid),
        sa.Column("class_ids", JSONB, nullable=False),
        sa.Column("synthetic", sa.Boolean, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("evidence_version", sa.Integer, nullable=False),
        sa.Column("question_version", sa.String(64), nullable=False),
        sa.Column("marking_key_version", sa.String(64)),
        sa.Column("attempt_context", JSONB, nullable=False),
        sa.Column("started_from_seed", sa.Boolean, nullable=False),
        sa.Column("mastery_before", JSONB, nullable=False),
        sa.Column("mastery_after", JSONB, nullable=False),
        sa.Column("mastery_level", sa.String(20)),
        sa.Column("level_status", sa.String(24), nullable=False),
        sa.Column("level_before", JSONB(none_as_null=True)),
        sa.Column("level_after", JSONB(none_as_null=True)),
        sa.Column("collection_context", JSONB, nullable=False),
        sa.CheckConstraint("route IN ('individual', 'school')", name="route_known"),
        sa.CheckConstraint(
            "level_status IN ('collected', 'collection_disabled', 'unsupported_source', "
            "'unlevelled', 'unreviewed', 'missing_timing', 'unapproved')",
            name="level_status_known",
        ),
        sa.CheckConstraint(
            "mastery_level IS NULL OR mastery_level IN ('knowledge', 'application', 'analysis')",
            name="level_known",
        ),
        sa.CheckConstraint(
            "level_status <> 'collected' OR (mastery_level IS NOT NULL AND level_after IS NOT NULL)",
            name="collected_has_level",
        ),
    )
    op.create_index(
        "ix_mastery_evidence_student_concept_time",
        "mastery_transition_evidence",
        ["student_id", "concept_id", "occurred_at"],
    )
    op.create_index(
        "ix_mastery_evidence_route_time", "mastery_transition_evidence", ["route", "occurred_at"]
    )
    op.execute("""
        CREATE FUNCTION prevent_mastery_evidence_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE'
             AND current_setting('nevo.retention_student', true) = OLD.student_id::text
             AND EXISTS (SELECT 1 FROM users WHERE id = OLD.student_id
                         AND retention_due_at <= now() AND retention_purged_at IS NULL)
             AND EXISTS (SELECT 1 FROM learner_purge_receipts WHERE student_id = OLD.student_id
                         AND status IN ('pending', 'retry')) THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION 'mastery transition evidence is immutable outside retention purge';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER mastery_evidence_immutable
          BEFORE UPDATE OR DELETE ON mastery_transition_evidence
          FOR EACH ROW EXECUTE FUNCTION prevent_mastery_evidence_mutation();
    """)


def downgrade() -> None:
    # A downgrade discards this new evidence; it never rewinds current mastery.
    op.drop_table("mastery_transition_evidence")
    op.execute("DROP FUNCTION prevent_mastery_evidence_mutation()")
