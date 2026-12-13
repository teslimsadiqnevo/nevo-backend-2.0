"""The billing address an invoice is addressed to (S102, AO-230).

Taken from the school's billing contact when the invoice is issued and kept
on the invoice, for the same reason as its name (S66): a PDF drawn on
download from today's address would readdress every past invoice.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from nevo.db.models.billing import BillingContact

FIELDS = ("addressLine1", "addressLine2", "city", "region", "postalCode", "country")


async def address_at_issue(
    session: AsyncSession, billing_contact_id: UUID | None
) -> dict[str, str | None] | None:
    if billing_contact_id is None:
        return None
    contact = await session.get(BillingContact, billing_contact_id)
    if contact is None:
        return None
    return {
        "addressLine1": contact.address_line1,
        "addressLine2": contact.address_line2,
        "city": contact.city,
        "region": contact.region,
        "postalCode": contact.postal_code,
        "country": contact.country,
    }


def address_lines(address: dict[str, str | None] | None) -> list[str]:
    """The address as an invoice prints it, one line each, blanks left out."""

    if not address:
        return []
    line_three = " ".join(
        part
        for part in (address.get("city"), address.get("region"), address.get("postalCode"))
        if part
    )
    return [
        line
        for line in (
            address.get("addressLine1"),
            address.get("addressLine2"),
            line_three,
            address.get("country"),
        )
        if line
    ]
