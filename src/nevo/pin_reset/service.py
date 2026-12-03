from nevo.pin_reset.ports import PinResetRepository


class PinResetService:
    def __init__(self, *, repository: PinResetRepository) -> None:
        self._repository = repository

    async def request_reset(self, *, school_code: str, login_identifier: str) -> None:
        await self._repository.notify_helpers(
            school_code=school_code, login_identifier=login_identifier
        )
