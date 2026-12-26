"""T5: a photo of paper working is read once, never kept, and marked like typed work.

ADR 0009 and Lydia's 21 Dec wording. The model call is faked here; what is
tested is what the route does with each answer, and that the photo goes no
further than the read.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from nevo.ai_gateway.errors import PromptTemplateNotFoundError
from nevo.ai_gateway.safety import SafetyBlocked, SafetyUnavailable
from nevo.api.ai_gateway import get_ai_gateway
from nevo.db.models.paper_work import PaperWorkEvidence
from nevo.paper_work import photo
from nevo.paper_work.photo import PhotoReaderUnavailable, parse_read
from tests.intelligence.test_learning_runtime_endpoints import run, start
from tests.intelligence.test_typed_paper_work_counts_as_the_pass import (
    paper_runtime as paper_runtime_fixture,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"a page of working"


class _Gateway:
    def __init__(self, answer: dict | str, *, fallback: bool = False) -> None:
        self.answer = answer if isinstance(answer, str) else json.dumps(answer)
        self.fallback = fallback
        self.requests: list = []

    async def generate(self, request):
        self.requests.append(request)
        return SimpleNamespace(text=self.answer, fallback_used=self.fallback)


class _Failing:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def generate(self, request):
        raise self.error


class _Slow:
    cancelled = False

    async def generate(self, request):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest.fixture(name="runtime")
def photo_runtime(monkeypatch):
    yield from paper_runtime_fixture.__wrapped__(monkeypatch)


def _send(runtime, gateway, sitting, *, body=PNG, kind="image/png", submission=None):
    runtime.client.app.dependency_overrides[get_ai_gateway] = lambda: gateway
    return runtime.client.post(
        f"/api/v1/students/me/lessons/{runtime.ids['lesson']}/paper-work/photo",
        params={
            "sessionId": sitting,
            "segmentId": str(runtime.ids["segment"]),
            "questionId": "q1",
            "clientSubmissionId": str(submission or uuid4()),
        },
        content=body,
        headers={"content-type": kind},
    )


def _rows(runtime):
    """This learner's rows only: the test database is shared across runs."""

    async def read():
        async with runtime.sessions() as session:
            return list(
                await session.scalars(
                    select(PaperWorkEvidence).where(
                        PaperWorkEvidence.student_id == runtime.ids["student"]
                    )
                )
            )

    return run(read())


def test_a_read_page_is_marked_and_only_the_lines_are_kept(runtime):
    sitting = start(runtime)
    gateway = _Gateway(
        {"person": False, "readable": True, "steps": [{"stepId": "s1", "written": "5"}]}
    )

    response = _send(runtime, gateway, sitting)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "read"
    assert body["message"] == "Got it. Nevo has read your working."
    assert body["work"]["countsAsCheckPass"] is True
    assert body["work"]["source"] == "photo"
    (row,) = _rows(runtime)
    assert row.source == "photo"
    assert row.marks[0]["written"] == "5"
    assert "a page of working" not in json.dumps(row.marks)
    (request,) = gateway.requests
    assert request.images[0].data == PNG
    assert request.model.startswith("claude-sonnet")


def test_someone_in_the_photo_reads_nothing_and_keeps_nothing(runtime):
    sitting = start(runtime)
    gateway = _Gateway({"person": True, "readable": True, "steps": []})

    body = _send(runtime, gateway, sitting).json()

    assert body["outcome"] == "person_in_photo"
    assert body["heading"] == "Let's try that again."
    assert body["message"] == (
        "There is someone in this photo, so Nevo has not read it. "
        "Take another one of just your working."
    )
    assert body["typedRouteAvailable"] is True
    assert _rows(runtime) == []


def test_unfinished_working_is_keep_going_with_no_marking(runtime):
    sitting = start(runtime)
    runtime_segment_two_steps(runtime)
    gateway = _Gateway(
        {"person": False, "readable": True, "steps": [{"stepId": "s1", "written": "5"}]}
    )

    body = _send(runtime, gateway, sitting).json()

    assert body["outcome"] == "keep_going"
    assert body["heading"] == "Keep going."
    assert body["message"] == (
        "Nevo has read what you have so far. "
        "Finish the rest and take another photo when you are done."
    )
    assert body["work"] is None
    assert _rows(runtime) == []


def runtime_segment_two_steps(runtime):
    from nevo.db.models.content import LessonSegment

    async def add():
        async with runtime.sessions.begin() as session:
            segment = await session.get(LessonSegment, runtime.ids["segment"])
            (question,) = segment.comprehension_checkpoints
            steps = [
                *question["guidedSteps"],
                {"id": "s2", "prompt": "Add", "answerType": "numeric", "answerKey": 7},
            ]
            segment.comprehension_checkpoints = [{**question, "guidedSteps": steps}]

    run(add())


def test_a_page_that_cannot_be_read_offers_the_typed_route(runtime):
    sitting = start(runtime)
    for gateway in (
        _Gateway({"person": False, "readable": False, "steps": []}),
        _Gateway({"person": False, "readable": True, "steps": []}),
    ):
        body = _send(runtime, gateway, sitting).json()
        assert body["outcome"] == "unreadable"
        assert body["heading"] == "Nevo couldn't read this one."
        assert body["message"].split("\n") == [
            "The photo might be too dark or blurry, or part of the page might be missing.",
            "Try another in good light with the whole page showing, or type your working instead.",
        ]
        assert body["typedRouteAvailable"] is True
    assert _rows(runtime) == []


def test_a_photo_the_safety_check_stops_offers_typing_and_never_a_retake(runtime):
    """Lydia, 26 Dec: the page would be stopped every time, so a retake is a loop."""
    sitting = start(runtime)
    response = _send(runtime, _Failing(SafetyBlocked()), sitting)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "type_instead"
    assert body["heading"] == "Let's do this another way."
    assert body["message"] == "Nevo can't use this photo. Type your working instead."
    assert body["typedRouteAvailable"] is True
    assert _rows(runtime) == []


def test_when_nevo_fails_the_child_is_not_told_it_was_their_photo(runtime):
    """Yinka, 24 Dec: a 503, so the app keeps the photo and offers to resend it."""
    sitting = start(runtime)
    for gateway in (
        _Gateway({"person": False, "readable": True, "steps": []}, fallback=True),
        _Gateway("not json"),
        _Gateway({"readable": True, "steps": [_line("s1", "5")]}),
        _Failing(SafetyUnavailable()),
        _Failing(PromptTemplateNotFoundError()),
    ):
        response = _send(runtime, gateway, sitting)
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == {"code": "photo_reader_unavailable"}
    assert _rows(runtime) == []


def test_a_slow_read_stops_before_heroku_ends_the_request(runtime, monkeypatch):
    """The cap is on the whole read, not on one silence from the model."""
    assert photo.MODEL_SECONDS < photo.READ_SECONDS <= 25
    monkeypatch.setattr(photo, "READ_SECONDS", 0.05)
    sitting = start(runtime)
    gateway = _Slow()

    response = _send(runtime, gateway, sitting)

    assert response.status_code == 503, response.text
    assert gateway.cancelled is True
    assert _rows(runtime) == []


def test_only_a_photo_is_accepted_and_only_up_to_the_limit(runtime):
    from nevo.domain.ai_gateway.entities import MAX_IMAGE_BYTES

    sitting = start(runtime)
    gateway = _Gateway({"person": False, "readable": True, "steps": []})
    assert _send(runtime, gateway, sitting, kind="image/gif").status_code == 415
    too_big = _send(runtime, gateway, sitting, body=b"x" * (MAX_IMAGE_BYTES + 1))
    assert too_big.status_code == 413
    assert gateway.requests == []


def test_continuing_without_a_photo_is_a_fact_for_the_teacher_and_nothing_for_the_child(
    runtime,
):
    sitting = start(runtime)
    response = runtime.client.post(
        f"/api/v1/students/me/lessons/{runtime.ids['lesson']}/paper-work/no-photo",
        json={"sessionId": sitting, "segmentId": str(runtime.ids["segment"]), "questionId": "q1"},
    )
    assert response.status_code == 204, response.text
    (row,) = _rows(runtime)
    assert row.source == "no_photo" and row.marks == []
    mine = runtime.client.get(f"/api/v1/students/me/lessons/{runtime.ids['lesson']}/paper-work")
    assert mine.status_code == 200 and mine.json() == []
    from nevo.api.paper_work import _response

    teacher_view = _response(row)
    assert teacher_view.status == "no_photo"
    assert teacher_view.counts_as_check_pass is False


def _line(step_id, written):
    return {"stepId": step_id, "written": written}


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ({"person": True}, "person_in_photo"),
        ({"person": False, "readable": True, "steps": []}, "unreadable"),
        (
            {"person": False, "readable": True, "steps": [{"stepId": "x", "written": "5"}]},
            "unreadable",
        ),
        (
            {"person": False, "readable": True, "steps": [{"stepId": "s1", "written": " "}]},
            "unreadable",
        ),
    ],
)
def test_anything_short_of_a_clean_read_is_never_a_guess(answer, outcome):
    assert parse_read(json.dumps(answer), ["s1"]).outcome == outcome


@pytest.mark.parametrize(
    "answer",
    [
        {"readable": True, "steps": [{"stepId": "s1", "written": "5"}]},
        {"person": "no", "readable": True},
        {"person": False, "readable": "yes", "steps": [{"stepId": "s1", "written": "5"}]},
    ],
)
def test_no_clear_answer_about_a_person_reads_nothing(answer):
    with pytest.raises(PhotoReaderUnavailable):
        parse_read(json.dumps(answer), ["s1"])


def test_the_words_are_lydias():
    assert photo.READ_LINE == "Got it. Nevo has read your working."
    assert " - " not in photo.READ_LINE
