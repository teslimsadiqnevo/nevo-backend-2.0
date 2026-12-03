from typing import Protocol


class PinResetRepository(Protocol):
    async def notify_helpers(self, *, school_code: str, login_identifier: str) -> None: ...
