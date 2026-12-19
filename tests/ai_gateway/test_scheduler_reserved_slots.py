"""Uploads cannot take every gateway slot (16 Dec)."""

import asyncio

import pytest

from nevo.ai_gateway.scheduler import PriorityRateLimitedScheduler, lesson_slots
from nevo.domain.ai_gateway.vocabulary import AiPriority


def test_lesson_writing_leaves_the_reserved_slots_free():
    assert lesson_slots(20, 4) == 16
    assert lesson_slots(16, 4) == 12
    assert lesson_slots(4, 4) == 2  # never fewer than half
    assert lesson_slots(1, 4) == 1


@pytest.mark.asyncio
async def test_a_question_is_answered_while_uploads_fill_their_slots():
    scheduler = PriorityRateLimitedScheduler(
        max_concurrency=6, requests_per_minute=1000, reserved_slots=2
    )
    release = asyncio.Event()
    running = 0
    peak = 0

    async def long_part():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await release.wait()
        running -= 1
        return "part"

    async def quick_answer():
        return "answer"

    parts = [
        asyncio.create_task(scheduler.execute(AiPriority.LESSON_GENERATION, long_part))
        for _ in range(10)
    ]
    await asyncio.sleep(0.05)
    assert peak == 4  # 6 slots, 2 kept back
    answer = await asyncio.wait_for(scheduler.execute(AiPriority.NARRATIVE, quick_answer), 1)
    assert answer == "answer"
    release.set()
    assert await asyncio.gather(*parts) == ["part"] * 10
    await scheduler.close()


@pytest.mark.asyncio
async def test_a_cancelled_call_still_queued_is_never_made():
    scheduler = PriorityRateLimitedScheduler(max_concurrency=1, requests_per_minute=1000)
    release = asyncio.Event()
    made = []

    async def call(name):
        made.append(name)
        await release.wait()
        return name

    running = asyncio.create_task(scheduler.execute(AiPriority.NARRATIVE, lambda: call("running")))
    await asyncio.sleep(0.01)
    queued = asyncio.create_task(scheduler.execute(AiPriority.NARRATIVE, lambda: call("queued")))
    await asyncio.sleep(0.01)
    queued.cancel()
    await asyncio.gather(queued, return_exceptions=True)
    release.set()
    assert await running == "running"
    assert await scheduler.execute(AiPriority.NARRATIVE, lambda: call("next")) == "next"
    assert made == ["running", "next"]
    await scheduler.close()
