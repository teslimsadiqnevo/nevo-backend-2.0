"""A made-up test learner's mastery evidence can be deleted, so it can be reset.

0198 made the evidence undeletable for everyone. The /me scenarios work by
deleting their seeded learner and making it again, so one that had answered a
question could never be reset. Teslim, 24 Dec: test learners only.

Decided from the row's own synthetic flag, which no update can change, so a
real learner's evidence can never be made to qualify. Everything else stands:
no updates, and a real learner's rows go only in a due, receipted purge.

0200 because 0199 is taken by work in progress.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261224_0200"
down_revision: str | Sequence[str] | None = "20261223_0198"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = """
CREATE OR REPLACE FUNCTION prevent_mastery_evidence_mutation() RETURNS trigger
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
  {synthetic}
  RAISE EXCEPTION 'mastery transition evidence is immutable outside retention purge';
END $$;
"""


def upgrade() -> None:
    op.execute(
        FUNCTION.format(synthetic="IF TG_OP = 'DELETE' AND OLD.synthetic THEN RETURN OLD; END IF;")
    )


def downgrade() -> None:
    op.execute(FUNCTION.format(synthetic=""))
