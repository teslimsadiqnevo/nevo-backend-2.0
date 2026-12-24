"""External school assessment marks and immutable correction history."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "20261224_0201"
down_revision: str | Sequence[str] | None = "20261224_0200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "school_assessments",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "school_id", sa.Uuid, sa.ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "class_id", sa.Uuid, sa.ForeignKey("classes.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("client_assessment_id", sa.Uuid, nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("academic_period", sa.String(80), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("scale", sa.String(40), nullable=False),
        sa.Column("max_mark", sa.Numeric(10, 3), nullable=False),
        sa.Column("period_start", sa.Date, nullable=False),
        sa.Column("period_end", sa.Date, nullable=False),
        sa.Column("assessed_on", sa.Date, nullable=False),
        sa.Column("provenance", sa.String(500), nullable=False),
        sa.Column("concept_ids", JSONB, nullable=False),
        sa.Column(
            "created_by_user_id",
            sa.Uuid,
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("school_id", "client_assessment_id", name="school_assessment_client"),
        sa.CheckConstraint("max_mark > 0", name="positive_maximum"),
        sa.CheckConstraint(
            "period_start <= assessed_on AND assessed_on <= period_end", name="assessment_in_period"
        ),
    )
    op.create_index(
        "ix_school_assessments_school_date", "school_assessments", ["school_id", "assessed_on"]
    )
    op.create_table(
        "school_assessment_results",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "assessment_id",
            sa.Uuid,
            sa.ForeignKey("school_assessments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "student_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("mark", sa.Numeric(10, 3)),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column(
            "updated_by_user_id",
            sa.Uuid,
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("assessment_id", "student_id", name="assessment_student"),
        sa.CheckConstraint("status IN ('scored', 'absent', 'missing')", name="status_known"),
        sa.CheckConstraint(
            "(status = 'scored' AND mark IS NOT NULL AND mark >= 0) OR (status <> 'scored' AND mark IS NULL)",
            name="mark_matches_status",
        ),
        sa.CheckConstraint("revision > 0", name="positive_revision"),
    )
    op.create_index("ix_school_results_student", "school_assessment_results", ["student_id"])
    op.create_table(
        "school_assessment_result_revisions",
        sa.Column("id", sa.Uuid, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "result_id",
            sa.Uuid,
            sa.ForeignKey("school_assessment_results.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "assessment_id",
            sa.Uuid,
            sa.ForeignKey("school_assessments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "student_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "actor_user_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("previous", JSONB(none_as_null=True)),
        sa.Column("current", JSONB, nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("result_id", "revision", name="school_result_revision"),
        sa.CheckConstraint("length(btrim(reason)) > 0", name="reason_required"),
    )
    op.create_index(
        "ix_school_result_revisions_student_date",
        "school_assessment_result_revisions",
        ["student_id", "recorded_at"],
    )
    op.execute("""
        CREATE FUNCTION prevent_school_result_revision_mutation() RETURNS trigger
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
          RAISE EXCEPTION 'school assessment result revisions are immutable outside retention purge';
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER school_result_revision_immutable
          BEFORE UPDATE OR DELETE ON school_assessment_result_revisions
          FOR EACH ROW EXECUTE FUNCTION prevent_school_result_revision_mutation();
    """)


def downgrade() -> None:
    op.drop_table("school_assessment_result_revisions")
    op.execute("DROP FUNCTION prevent_school_result_revision_mutation()")
    op.drop_table("school_assessment_results")
    op.drop_table("school_assessments")
