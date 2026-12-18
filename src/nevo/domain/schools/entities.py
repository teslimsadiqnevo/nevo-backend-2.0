from dataclasses import dataclass
from uuid import UUID

from nevo.domain.accounts.vocabulary import AuthMethod


@dataclass(frozen=True, slots=True)
class SchoolClassSummary:
    id: UUID
    name: str
    year_group: int | None


@dataclass(frozen=True, slots=True)
class SchoolLookup:
    school_id: UUID
    school_name: str
    slug: str | None
    auth_method: AuthMethod
    classes: list[SchoolClassSummary]
    #: S98 (AO-021): the sign-in page by slug names the provider ("Sign in
    #: with Google") and where the school is, so a child knows it is theirs.
    sso_provider: str | None = None
    place: str | None = None
