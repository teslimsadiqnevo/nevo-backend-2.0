"""A parent's open request asks for the whole permission (L241).

0207, 28 December 2026. Lydia: handling outside Nigeria is part of the single
permission. A link already sent, and not answered, asked about using Nevo
alone. It now asks both, so its parent is not asked twice.

A parent who has already agreed to half is not changed: nobody may agree for
them. Their child is held and the school sends the request again.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261228_0207"
down_revision: str | Sequence[str] | None = "20261228_0206"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO consent_invitation_items (invitation_id, consent_type)
        SELECT DISTINCT invitation.id, kind.consent_type::consent_type
        FROM consent_invitations AS invitation
        JOIN consent_invitation_items AS item ON item.invitation_id = invitation.id
        CROSS JOIN (VALUES ('data_processing'), ('cross_border_transfer')) AS kind(consent_type)
        WHERE invitation.accepted_at IS NULL
          AND invitation.revoked_at IS NULL
          AND item.consent_type IN ('data_processing', 'cross_border_transfer')
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    """Nothing to undo: which half a request began with is not kept."""
