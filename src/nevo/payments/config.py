import logging
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from nevo.domain.billing.vocabulary import PricingCurrency


class PaystackSettings(BaseSettings):
    """Paystack processor configuration.

    Both keys can be set at once, and PAYSTACK_MODE says which one is used:

    - ``PAYSTACK_LIVE_SECRET_KEY`` (or the older ``PAYSTACK_SECRET_KEY``):
      real cards, real money.
    - ``PAYSTACK_TEST_SECRET_KEY``: Paystack's test mode, test cards only.
    - ``PAYSTACK_MODE``: ``live`` (the default) or ``test``.

    A key in the wrong slot (a test key as the live one, or the reverse) is
    refused and logged rather than used, so a typo cannot take real money in
    "test" or hand out months for test cards in "live".
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    #: Unset: live, unless the only key set is a test one.
    configured_mode: Literal["live", "test"] | None = Field(
        default=None, validation_alias="PAYSTACK_MODE"
    )
    live_secret_key: SecretStr | None = Field(
        default=None, validation_alias="PAYSTACK_LIVE_SECRET_KEY"
    )
    test_secret_key: SecretStr | None = Field(
        default=None, validation_alias="PAYSTACK_TEST_SECRET_KEY"
    )
    #: The single key this used to take. It fills the slot its prefix says
    #: (sk_test_ or not) when that slot's own variable is unset.
    legacy_secret_key: SecretStr | None = Field(
        default=None, validation_alias="PAYSTACK_SECRET_KEY"
    )
    base_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("https://api.paystack.co"),
        validation_alias="PAYSTACK_BASE_URL",
    )
    callback_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:3000/billing/payment-complete"),
        validation_alias="PAYSTACK_CALLBACK_URL",
    )
    #: Where Paystack returns a /me learner after checkout. Proposed path, to
    #: be confirmed with the frontend. The return is only a screen: the month
    #: is granted by the webhook, never by arriving here.
    me_callback_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:3000/me/billing/complete"),
        validation_alias="PAYSTACK_ME_CALLBACK_URL",
    )
    currency: PricingCurrency = Field(
        default=PricingCurrency.NGN,
        validation_alias="PAYSTACK_CURRENCY",
    )
    auto_charge_enabled: bool = Field(
        default=True,
        validation_alias="PAYSTACK_AUTO_CHARGE_ENABLED",
    )

    @property
    def mode(self) -> Literal["live", "test"]:
        if self.configured_mode is not None:
            return self.configured_mode
        only_test = self.key_for("test") is not None and self.key_for("live") is None
        return "test" if only_test else "live"

    @property
    def test_mode(self) -> bool:
        return self.mode == "test"

    def key_for(self, mode: str) -> SecretStr | None:
        """The key for ``mode``, or None when unset or in the wrong slot."""

        legacy = self.legacy_secret_key
        legacy_is_test = legacy is not None and legacy.get_secret_value().startswith("sk_test_")
        if mode == "test":
            key = self.test_secret_key or (legacy if legacy_is_test else None)
            ok = key is not None and key.get_secret_value().startswith("sk_test_")
        else:
            key = self.live_secret_key or (None if legacy_is_test else legacy)
            ok = key is not None and not key.get_secret_value().startswith("sk_test_")
        if key is not None and not ok:
            logger.error("Paystack %s key refused: it is not a %s key", mode, mode)
            return None
        return key

    @property
    def secret_key(self) -> SecretStr | None:
        """The key payments use now, by PAYSTACK_MODE."""

        return self.key_for(self.mode)


logger = logging.getLogger(__name__)
