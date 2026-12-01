"""S28: the signal catalogue names every break type the server accepts.

The signals route has taken stop_for_day since the comprehension gate, but the
published catalogue still read micro|movement|consolidation|full, so a client
asserting against GET /api/v1/signals/catalogue would refuse a type the server
takes.
"""

from nevo.api.signals import BREAK_TYPES
from nevo.domain.intelligence.vocabulary import BreakType
from nevo.domain.signal_events.catalogue import SIGNAL_CONTRACTS


def test_every_break_contract_lists_every_break_type():
    expected = {member.value for member in BreakType}
    assert expected == BREAK_TYPES
    lines = [
        key
        for contract in SIGNAL_CONTRACTS.values()
        for key in contract.payload
        if key.startswith("breakType")
    ]
    assert len(lines) == 5
    for line in lines:
        assert set(line.removeprefix("breakType: ").split("|")) == expected
