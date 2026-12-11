"""SAFETY_POLICY_V2_ME: the v2 check for a /me learner's own upload, and nobody else's.

11 Dec. A /me group-work file (a strategy report whose cover page lists the
group's names and matric numbers) was refused whole by v1. Under v2 a /me
source is checked part by part and Lydia's ruling A releases what is
flagged with the part named. Schools stay on v1 until v2 has its staged
acceptance run and Lydia's sign-off, so this switch must not reach them.
"""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from nevo.ai_gateway.config import AiGatewaySettings
from nevo.ai_gateway.safety import (
    ContentSafetyGuard,
    LessonSafetyContext,
    SafetyBlocked,
    safety_from_settings,
)
from nevo.ai_gateway.service import AiGatewayService
from nevo.content_parsing.service import ContentParsingService
from nevo.domain.content_parsing.entities import ContentParseRequest
from nevo.domain.intelligence.vocabulary import LessonSourceType
from tests.test_a_refused_lesson_text_says_so import FakeRepository


def _context() -> LessonSafetyContext:
    return LessonSafetyContext(
        subject="Business",
        level="unspecified",
        curriculum="unspecified",
        source_type="docx",
        uploader_provenance="authenticated_account",
        review_status="not_reviewed",
    )


async def _payload_sent(guard_kwargs: dict, *, individual: bool) -> dict:
    sent: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "content_safety_decision",
                        "input": {"findings": []}
                        if "findings" in json.dumps(sent[-1]["tools"])
                        else {"action": "allow", "categories": [], "reason": "ok"},
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        guard = ContentSafetyGuard(api_key="test-only", client=client, **guard_kwargs)
        await guard.check(
            "Jumia operates in eight African markets.",
            phase="lesson_source",
            lesson_context=_context(),
            individual=individual,
        )
    return sent[0]


def _is_v2(payload: dict) -> bool:
    return "lessonContext" in json.loads(payload["messages"][0]["content"][0]["text"])


@pytest.mark.asyncio
async def test_the_me_switch_gives_a_me_source_v2_and_a_school_source_v1() -> None:
    assert _is_v2(await _payload_sent({"policy_v2_me": True}, individual=True))
    assert not _is_v2(await _payload_sent({"policy_v2_me": True}, individual=False))


@pytest.mark.asyncio
async def test_with_the_me_switch_off_a_me_source_stays_on_v1() -> None:
    assert not _is_v2(await _payload_sent({}, individual=True))


@pytest.mark.asyncio
async def test_the_everyone_switch_still_covers_schools() -> None:
    assert _is_v2(await _payload_sent({"policy_v2": True}, individual=False))


@pytest.mark.parametrize("settings_type", [AiGatewaySettings])
def test_the_me_switch_is_read_from_the_environment(monkeypatch, settings_type) -> None:
    monkeypatch.setenv("SAFETY_POLICY_V2_ME", "true")
    guard = safety_from_settings(settings_type())
    assert guard.uses_v2(individual=True) is True
    assert guard.uses_v2(individual=False) is False


class _Gateway(AiGatewayService):
    """A real gateway type, so the parse takes its safety path, judging by rule."""

    def __init__(self, guard: ContentSafetyGuard) -> None:
        self._safety = guard
        self.calls: list[dict] = []

    async def check_content(self, text, *, requester_user_id, phase, lesson_context, **extra):
        self.calls.append({"phase": phase, "section": lesson_context.section_id, **extra})
        if phase == "lesson_source":
            raise SafetyBlocked(("privacy_abuse",), phase, disposition="block")

    async def generate(self, request):
        raise AssertionError("a refused source chunk is never sent to the model")


SOURCE = "[Page 1]\nGroup 1: Ada Okafor 230207121, Tunde Bello 230207079."


async def _parse(guard: ContentSafetyGuard, *, individual: bool):
    gateway = _Gateway(guard)
    repository = FakeRepository()
    await ContentParsingService(repository=repository, ai_gateway=gateway).parse(
        request=ContentParseRequest(
            title="Jumia strategy",
            source_type=LessonSourceType.PDF,
            source_text=SOURCE,
            source_metadata={"meAudience": "individual"} if individual else {},
        ),
        requested_by_user_id=uuid4(),
    )
    return gateway, repository.parsed


@pytest.mark.asyncio
async def test_a_me_upload_is_checked_part_by_part_and_its_flagged_part_released() -> None:
    gateway, parsed = await _parse(ContentSafetyGuard(policy_v2_me=True), individual=True)

    assert gateway.calls == [
        {"phase": "lesson_source", "section": "source-chunk-1", "individual": True}
    ]
    notes = [item["code"] for item in parsed.review_notes]
    assert "lesson_text_flagged_released" in notes


@pytest.mark.asyncio
async def test_a_school_upload_is_still_checked_whole_under_v1() -> None:
    with pytest.raises(SafetyBlocked):
        await _parse(ContentSafetyGuard(policy_v2_me=True), individual=False)
