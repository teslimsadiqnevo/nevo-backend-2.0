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

    async def check(self, text, *, phase, **kwargs):
        self.phases.append(phase.split(":")[0])
        await asyncio.sleep(self.delay)
        if self.block_input and phase.startswith("input:"):
            raise SafetyBlocked()


class SlowProvider(SequenceProvider):
    def __init__(self, responses, *, delay: float = 0.05) -> None:
        super().__init__(responses)
        self.delay = delay
        self.finished = 0

    async def generate(self, request):
        await asyncio.sleep(self.delay)
        response = await super().generate(request)
        self.finished += 1
        return response


def _gateway(provider, safety):
    service, calls, _ = service_with(provider)
    service._safety = safety
    return service, calls


@pytest.mark.asyncio
async def test_a_plain_answer_is_screened_once_on_the_way_in_and_once_on_the_way_out():
    safety = RecordingSafety()
    provider = SlowProvider([provider_response("Plants make food using light.")])
    service, _ = _gateway(provider, safety)

    started = asyncio.get_running_loop().time()
    result = await service.generate(replace(request(), low_latency_safety=True))
    took = asyncio.get_running_loop().time() - started

    assert result.text == "Plants make food using light."
    assert safety.phases == ["input", "final"]
    # The input screen and the model ran side by side: two 0.05s steps and a
    # final screen take about 0.10s, not 0.15s.
    assert took < 0.14


@pytest.mark.asyncio
async def test_without_it_the_screens_are_as_they_were():
    safety = RecordingSafety()
    provider = SlowProvider([provider_response("Plants make food using light.")])
    service, _ = _gateway(provider, safety)

    await service.generate(request())

    assert safety.phases == ["input", "output", "final"]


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
