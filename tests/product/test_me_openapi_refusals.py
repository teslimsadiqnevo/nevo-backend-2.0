"""ME-K3 to K5: the app's contract check reads /me refusals and late fields from the schema."""

import pytest

from nevo.main import app


@pytest.fixture(scope="module")
def spec():
    return app.openapi()


@pytest.mark.parametrize(
    ("path", "method", "statuses"),
    [
        ("/api/v1/me/checkout", "post", {"403", "404", "409", "422", "502", "503"}),
        ("/api/v1/uploads", "post", {"403"}),
        ("/api/v1/me/guardian-invite", "post", {"403", "409", "422", "429"}),
        ("/api/v1/me/guardian-invite/resend", "post", {"409", "429"}),
        ("/api/v1/guardian/{token}", "get", {"404", "410"}),
        ("/api/v1/guardian/{token}/consent", "post", {"404", "410"}),
        ("/api/v1/auth/verify-email", "post", {"400", "429"}),
        ("/api/v1/auth/register", "post", {"422"}),
        ("/api/v1/me/checks/{lesson_id}/prediction", "get", {"404"}),
        ("/api/v1/me/mastery", "get", {"403"}),
    ],
)
def test_each_me_refusal_is_documented(spec, path, method, statuses):
    assert statuses <= set(spec["paths"][path][method]["responses"]), path


def test_the_final_refusal_shapes_are_in_the_schema(spec):
    schemas = spec["components"]["schemas"]
    assert {"code", "offer", "guardianContact", "paymentConfirming", "upgradeTo", "usage"} <= set(
        schemas["UploadRefusal"]["properties"]
    )
    assert {"code", "reference", "paymentUrl"} <= set(schemas["PaymentAbandoned"]["properties"])


def test_the_late_me_fields_are_in_the_schema(spec):
    schemas = spec["components"]["schemas"]
    detail = schemas["LessonDetailResponse"]["properties"]
    assert {"flaggedPassages", "refusedPassages", "heldSections", "progress"} <= set(detail)
    assert "safetyFlagged" in schemas["LessonSegmentResponse"]["properties"]
    assert "calibration" in schemas["LessonQuestionAttemptResponse"]["properties"]
    assert "resendAfterSeconds" in schemas["CodeSent"]["properties"]
