"""Ask Nevo's screening runs beside the model, and still screens every word delivered."""

import asyncio
from dataclasses import replace

import pytest

from nevo.ai_gateway.safety import SafetyBlocked

from .fakes import SequenceProvider
from .test_service import provider_response, request, service_with


class RecordingSafety:
    """Records each screen, and how long the model had been running at the time."""

    def __init__(self, *, block_input: bool = False, delay: float = 0.05) -> None:
        self.phases: list[str] = []
        self.block_input = block_input
        self.delay = delay
        self.done = 0

    async def check(self, text, *, phase, **kwargs):
        self.phases.append(phase.split(":")[0])
        await asyncio.sleep(self.delay)
        if self.block_input and phase.startswith("input:"):
            raise SafetyBlocked()
        self.done += 1


class SlowProvider(SequenceProvider):
    def __init__(self, responses, *, delay: float = 0.05) -> None:
        super().__init__(responses)
        self.delay = delay
        self.finished = 0
        self.safety: RecordingSafety | None = None
        self.screens_done_at_start: int | None = None

    async def generate(self, request):
        if self.safety is not None and self.screens_done_at_start is None:
            self.screens_done_at_start = self.safety.done
        await asyncio.sleep(self.delay)
        response = await super().generate(request)
        self.finished += 1
        return response


def _gateway(provider, safety):
    service, calls, _ = service_with(provider)
    service._safety = safety
    provider.safety = safety
    return service, calls


@pytest.mark.asyncio
async def test_a_plain_answer_is_screened_once_on_the_way_in_and_once_on_the_way_out():
    safety = RecordingSafety()
    provider = SlowProvider([provider_response("Plants make food using light.")])
    service, _ = _gateway(provider, safety)

    result = await service.generate(replace(request(), low_latency_safety=True))

    assert result.text == "Plants make food using light."
    assert safety.phases == ["input", "final"]
    # The input screen and the model ran side by side: the model had started
    # before the input screen finished. Order, not elapsed time, which a busy
    # machine stretches.
    assert provider.screens_done_at_start == 0


@pytest.mark.asyncio
async def test_without_it_the_screens_are_as_they_were():
    safety = RecordingSafety()
    provider = SlowProvider([provider_response("Plants make food using light.")])
    service, _ = _gateway(provider, safety)

    await service.generate(request())

    assert safety.phases == ["input", "output", "final"]
    assert provider.screens_done_at_start == 1


@pytest.mark.asyncio
async def test_a_blocked_question_discards_the_answer():
    safety = RecordingSafety(block_input=True, delay=0.01)
    provider = SlowProvider([provider_response("An answer nobody may see.")], delay=0.2)
    service, calls = _gateway(provider, safety)

    with pytest.raises(SafetyBlocked):
        await service.generate(replace(request(), low_latency_safety=True))

    await asyncio.sleep(0.25)
    # The model was stopped, never finished, and nothing was recorded as sent.
    assert provider.finished == 0
    assert "final" not in safety.phases
    assert calls.audits == []
