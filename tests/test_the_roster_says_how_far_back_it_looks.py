"""S22: the class roster says how far back its observations look, and its 403."""

from __future__ import annotations

import inspect

from nevo.api import frontend_unblockers
from nevo.api.frontend_unblockers import OBSERVATION_WINDOW_DAYS, ClassStudentResponse
from nevo.main import app


def test_every_row_carries_the_window() -> None:
    field = ClassStudentResponse.model_fields["observation_window_days"]
    assert field.alias == "observationWindowDays"
    assert field.default == OBSERVATION_WINDOW_DAYS == 30


def test_the_window_is_the_one_the_read_uses() -> None:
    source = inspect.getsource(frontend_unblockers._student_observations)
    assert "timedelta(days=OBSERVATION_WINDOW_DAYS)" in source


def test_the_403_is_documented() -> None:
    route = app.openapi()["paths"]["/api/v1/classes/{class_id}/students"]["get"]
    assert "class_students_forbidden" in route["responses"]["403"]["description"]
    schema = app.openapi()["components"]["schemas"]["ClassStudentResponse"]
    assert "observationWindowDays" in schema["properties"]
