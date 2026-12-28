from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nevo.api.auth import authenticated_principal
from nevo.api.consent import router
from nevo.consent.service import ConsentService
from nevo.domain.accounts.vocabulary import (
    ConsentStatus,
)
from nevo.domain.auth.entities import AuthPrincipal
from nevo.domain.consent.vocabulary import LEARNING_PERMISSION
from nevo.domain.permissions.entities import PermissionSnapshot
from nevo.domain.permissions.vocabulary import PermissionScope
from nevo.permissions.service import PermissionService
from tests.permissions.fakes import (
    DeterministicInvitationTokens,
    FakePasswordHasher,
    MemoryPermissionRepository,
)

from .fakes import FixedConsentTokenService, MemoryConsentRepository

NOW = datetime(2026, 7, 4, 12, 0, tzinfo=UTC)


def client_for(
    *,
    role: str,
    scopes: frozenset[PermissionScope],
) -> tuple[TestClient, PermissionSnapshot, MemoryConsentRepository]:
    snapshot = PermissionSnapshot(
        user_id=uuid4(),
        school_id=uuid4(),
        role=role,
        status="active",
        school_auth_method="email_password",
        assigned_scopes=scopes,
    )
    principal = AuthPrincipal(
        user_id=snapshot.user_id,
        role=role,
        session_id=uuid4(),
    )
    permissions = PermissionService(
        repository=MemoryPermissionRepository([snapshot]),
        invitation_tokens=DeterministicInvitationTokens(),
        password_hasher=FakePasswordHasher(),
        now=lambda: NOW,
    )
    repository = MemoryConsentRepository()
    consent_service = ConsentService(
        repository=repository,
        token_service=FixedConsentTokenService(),
        public_base_url="https://app.nevo.test",
        now=lambda: NOW,
    )
    app = FastAPI()
    app.state.permission_service = permissions
    app.state.consent_service = consent_service
    app.dependency_overrides[authenticated_principal] = lambda: principal
    app.include_router(router)
    return TestClient(app), snapshot, repository


def test_senco_can_confirm_school_collected_consent() -> None:
    client, _, _ = client_for(
        role="senco_admin",
        scopes=frozenset(),
    )
    student_id = uuid4()

    response = client.post(
        "/api/v1/consents/school-confirmations",
        json={
            "studentId": str(student_id),
            "consentTypes": ["cross_border_transfer", "data_processing"],
            "confirmedVia": "written",
        },
    )

    assert response.status_code == 200
    assert response.json()[0]["studentId"] == str(student_id)
    assert response.json()[0]["confirmationSource"] == "school"


def test_non_senco_cannot_manage_consent() -> None:
    client, _, _ = client_for(
        role="other_admin",
        scopes=frozenset({PermissionScope.BILLING}),
    )

    response = client.post(
        "/api/v1/consents/school-confirmations",
        json={
            "studentId": str(uuid4()),
            "consentTypes": ["cross_border_transfer", "data_processing"],
            "confirmedVia": "written",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "permission_denied"


def test_parent_request_is_queued_without_exposing_token() -> None:
    client, _, _ = client_for(
        role="senco_admin",
        scopes=frozenset(),
    )

    response = client.post(
        f"/api/v1/students/{uuid4()}/parent-consent-requests",
        json={
            "parentName": "Ada Parent",
            "parentContact": "ada@example.com",
            "contactMethod": "email",
            "consentTypes": ["cross_border_transfer", "data_processing"],
        },
    )

    assert response.status_code == 202
    assert response.json()["deliveryStatus"] == "queued"
    assert "token" not in response.json()
    assert "consent_url" not in response.json()


def test_bulk_parent_requests_report_each_child_separately() -> None:
    client, _, _ = client_for(
        role="senco_admin",
        scopes=frozenset(),
    )
    first_student = uuid4()
    second_student = uuid4()

    response = client.post(
        "/api/v1/consents/parent-consent-requests/bulk",
        json={
            "requests": [
                {
                    "studentId": str(first_student),
                    "parentName": "Ada Parent",
                    "parentContact": "ada@example.com",
                    "contactMethod": "email",
                    "consentTypes": ["cross_border_transfer", "data_processing"],
                },
                {
                    "studentId": str(second_student),
                    "parentName": "Tunde Parent",
                    "parentContact": "tunde@example.com",
                    "contactMethod": "email",
                    "consentTypes": ["cross_border_transfer", "data_processing"],
                },
            ]
        },
    )

    assert response.status_code == 207
    assert [row["studentId"] for row in response.json()] == [
        str(first_student),
        str(second_student),
    ]
    assert all(row["queued"] for row in response.json())
    assert all("token" not in row["request"] for row in response.json())


def test_public_parent_completion_consumes_invitation() -> None:
    client, _, _ = client_for(
        role="senco_admin",
        scopes=frozenset(),
    )
    student_id = uuid4()
    client.post(
        f"/api/v1/students/{student_id}/parent-consent-requests",
        json={
            "parentName": "Ada Parent",
            "parentContact": "ada@example.com",
            "contactMethod": "email",
        },
    )

    answer = {
        "token": FixedConsentTokenService.token,
        "grantedTypes": ["cross_border_transfer", "data_processing"],
    }
    first = client.post("/api/v1/consents/parent/complete", json=answer)
    second = client.post("/api/v1/consents/parent/complete", json=answer)

    assert first.status_code == 200
    assert first.json()["studentId"] == str(student_id)
    assert second.status_code == 400
    assert second.json()["detail"]["code"] == "invalid_consent_invitation"


def test_student_gate_reports_pending_and_confirmed() -> None:
    client, snapshot, repository = client_for(
        role="student",
        scopes=frozenset(),
    )

    pending = client.get("/api/v1/students/me/consent-gate")
    repository.set_permission(snapshot.user_id, ConsentStatus.CONFIRMED, NOW)
    confirmed = client.get("/api/v1/students/me/consent-gate")

    assert pending.status_code == 200
    assert not pending.json()["granted"]
    assert pending.json()["blocked"] is True
    assert confirmed.status_code == 200
    assert confirmed.json()["granted"]
    assert confirmed.json()["blocked"] is False


def test_a_dead_link_already_consented_answers_410_with_confirmed_at() -> None:
    """S5 R9: sign-in, not "ask the school for a new link"."""

    from nevo.domain.consent.entities import ConsentAlreadyGiven
    from nevo.domain.consent.vocabulary import ParentContactMethod

    client, _, repository = client_for(role="senco_admin", scopes=frozenset())
    given = ConsentAlreadyGiven(
        consent_types=LEARNING_PERMISSION,
        confirmed_at=NOW,
        parent_contact="ada@example.com",
        parent_contact_method=ParentContactMethod.EMAIL,
        parent_account_ready=True,
    )

    async def already(*, token_digest: str) -> ConsentAlreadyGiven:
        del token_digest
        return given

    repository.consent_already_given = already  # type: ignore[method-assign]

    read = client.get(f"/api/v1/consents/parent/{FixedConsentTokenService.token}")
    answer = client.post(
        "/api/v1/consents/parent/complete",
        json={
            "token": FixedConsentTokenService.token,
            "grantedTypes": ["cross_border_transfer", "data_processing"],
        },
    )

    for response in (read, answer):
        assert response.status_code == 410
        detail = response.json()["detail"]
        assert detail["code"] == "consent_already_given"
        assert detail["confirmedAt"] == "2026-07-04T12:00:00Z"
        assert detail["consentTypes"] == ["cross_border_transfer", "data_processing"]
        assert detail["parentContact"] == "ada@example.com"
        assert detail["parentAccountReady"] is True
    spec = client.app.openapi()  # type: ignore[attr-defined]
    assert "410" in spec["paths"]["/api/v1/consents/parent/{token}"]["get"]["responses"]


def test_a_school_resends_a_parents_consent_request_by_link() -> None:
    """S61: send it again after activation without retyping the parent."""

    client, _, repository = client_for(role="senco_admin", scopes=frozenset())
    student_id = uuid4()
    first = client.post(
        f"/api/v1/students/{student_id}/parent-consent-requests",
        json={
            "parentName": "Ada Parent",
            "parentContact": "ada@example.com",
            "contactMethod": "email",
        },
    )
    link_id = first.json()["parentLinkId"]
    url = f"/api/v1/students/{student_id}/parent-links/{link_id}/consent-request/resend"

    again = client.post(url, json={})
    assert again.status_code == 202
    assert again.json()["consentTypes"] == ["cross_border_transfer", "data_processing"]
    assert again.json()["deliveryStatus"] == "queued"
    drafts = list(repository.requests.values())
    assert drafts[-1].parent_contact == "ada@example.com"
    assert drafts[-1].parent_name == "Ada Parent"

    # An older client naming half of it still sends the whole permission.
    half = client.post(url, json={"consentType": "cross_border_transfer"})
    assert half.status_code == 202
    assert half.json()["consentTypes"] == ["cross_border_transfer", "data_processing"]

    missing = client.post(
        f"/api/v1/students/{student_id}/parent-links/{uuid4()}/consent-request/resend",
        json={},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "parent_link_not_found"

    # The newest send is the one the parent answers.
    client.post(url, json={})
    client.post(
        "/api/v1/consents/parent/complete",
        json={
            "token": FixedConsentTokenService.token,
            "grantedTypes": ["cross_border_transfer", "data_processing"],
        },
    )
    done = client.post(url, json={})
    assert done.status_code == 409
    assert done.json()["detail"]["code"] == "consent_already_given"
