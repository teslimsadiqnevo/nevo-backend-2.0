"""A failed upload leaves nothing running to hold up the next one.

On 18 Dec a whole textbook was uploaded to /me twice. Each run started about
1,380 source checks at once, ran out of database connections and failed - and
its checks carried on. A three-page file sent next waited twelve minutes
behind about 2,300 of them, in a demo.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from nevo.ai_gateway.safety import ContentSafetyGuard
from nevo.ai_gateway.service import AiGatewayService
from nevo.content_parsing import service
from nevo.content_parsing.failures import UploadReasonCode, failure_code, failure_reason
from nevo.content_parsing.service import (
    MAX_PARTS,
    PARALLEL_CHECKS,
    ContentParsingService,
    LessonTooLongError,
)
from nevo.domain.content_parsing.entities import ContentParseRequest
from nevo.domain.intelligence.vocabulary import LessonSourceType


class _Gateway(AiGatewayService):
    """Counts the source checks in flight; the fifth loses its connection."""

    def __init__(self) -> None:
        self._safety = ContentSafetyGuard(policy_v2_me=True)
        self.started = self.running = self.most = self.finished = 0

    async def check_content(self, text, **_):
        self.started += 1
        mine = self.started
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(0.01)
            if mine == 5:
                raise TimeoutError("QueuePool limit of size 10 overflow 1 reached")
            await asyncio.sleep(0.01)
            self.finished += 1
        finally:
            self.running -= 1

    async def generate(self, request):
        raise AssertionError("nothing is written once a check has failed")


async def _parse(gateway: _Gateway, parts: int) -> None:
    await ContentParsingService(repository=object(), ai_gateway=gateway).parse(  # type: ignore[arg-type]
        request=ContentParseRequest(
            title="Numerical analysis",
            source_type=LessonSourceType.PDF,
            source_text="word " * (service.PART_CHARS // 5 * parts),
            source_metadata={"meAudience": "individual"},
        ),
        requested_by_user_id=uuid4(),
    )


@pytest.mark.asyncio
async def test_a_failed_check_stops_the_rest() -> None:
    gateway = _Gateway()
    with pytest.raises(TimeoutError, match="QueuePool"):
        await _parse(gateway, 60)

    assert gateway.running == 0
    started, finished = gateway.started, gateway.finished
    await asyncio.sleep(0.1)
    assert (gateway.started, gateway.finished) == (started, finished)
    assert started < 60


@pytest.mark.asyncio
async def test_only_a_few_checks_run_at_once() -> None:
    gateway = _Gateway()
    with pytest.raises(TimeoutError):
        await _parse(gateway, 60)
    assert gateway.most == PARALLEL_CHECKS


@pytest.mark.asyncio
async def test_a_whole_book_is_refused_before_anything_is_checked() -> None:
    gateway = _Gateway()
    with pytest.raises(LessonTooLongError) as refused:
        await _parse(gateway, MAX_PARTS * 2)

    assert gateway.started == 0
    # The sentence the worker's own time limit already gives, and its code.
    assert failure_reason(refused.value) == failure_reason(TimeoutError("timed out"))
    assert failure_code(refused.value) is UploadReasonCode.PREPARATION_TIMEOUT
    stored = f"{type(refused.value).__name__}: {refused.value}"
    assert failure_code(stored) is UploadReasonCode.PREPARATION_TIMEOUT


@pytest.mark.asyncio
async def test_a_run_that_stops_takes_its_early_rewrites_with_it(monkeypatch) -> None:
    rewrite: list[asyncio.Task] = []

    async def stops(self, *, started, **_):
        task = asyncio.create_task(asyncio.sleep(60))
        started.add(task)
        rewrite.append(task)
        raise TimeoutError

    monkeypatch.setattr(ContentParsingService, "_parse", stops)
    with pytest.raises(TimeoutError):
        await _parse(_Gateway(), 1)
    await asyncio.gather(*rewrite, return_exceptions=True)
    assert rewrite[0].cancelled()
