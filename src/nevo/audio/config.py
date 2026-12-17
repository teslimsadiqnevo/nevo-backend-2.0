from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AudioSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    yarngpt_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="YARNGPT_API_KEY",
    )
    #: Several YarnGPT keys, comma-separated, used in order. When one runs out
    #: of credit, narration moves on to the next by itself, and comes back to
    #: a key once it has credit again. YARNGPT_API_KEY, if also set, is tried
    #: after these.
    yarngpt_api_keys: SecretStr | None = Field(
        default=None,
        validation_alias="YARNGPT_API_KEYS",
    )

    def yarngpt_keys(self) -> list[str]:
        """Every configured key, in order, each once."""

        raw = [
            *(self.yarngpt_api_keys.get_secret_value().split(",") if self.yarngpt_api_keys else []),
            *([self.yarngpt_api_key.get_secret_value()] if self.yarngpt_api_key else []),
        ]
        return list(dict.fromkeys(key.strip() for key in raw if key.strip()))

    yarngpt_api_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("https://api.yarngpt.ai/api/v1/tts"),
        validation_alias="YARNGPT_API_URL",
    )
    yarngpt_voice: str | None = Field(default=None, validation_alias="YARNGPT_VOICE")
    supabase_url: AnyHttpUrl | None = Field(
        default=None,
        validation_alias="SUPABASE_URL",
    )
    supabase_service_role_key: SecretStr | None = Field(
        default=None,
        validation_alias="SUPABASE_SERVICE_ROLE_KEY",
    )
    supabase_storage_bucket: str = Field(
        default="lesson-media",
        validation_alias="SUPABASE_STORAGE_BUCKET",
    )
    supabase_storage_public: bool = Field(
        default=True,
        validation_alias="SUPABASE_STORAGE_PUBLIC",
    )
    #: Photographs of signed consent forms go here, never with lesson media.
    #: The bucket must be private in Supabase; see build_consent_storage.
    consent_storage_bucket: str | None = Field(
        default=None,
        validation_alias="CONSENT_STORAGE_BUCKET",
    )
    supabase_signed_url_ttl_seconds: int = Field(
        default=604_800,
        validation_alias="SUPABASE_SIGNED_URL_TTL_SECONDS",
    )
