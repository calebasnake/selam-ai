from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_embed_model: str = "gemini-embedding-001"

    supabase_url: str
    supabase_service_role_key: str

    default_tenant_slug: str = "smile-dental"
    telegram_bot_token: str = ""
    admin_chat_id: str = ""

    admin_api_key: str = ""
    timezone: str = "Africa/Addis_Ababa"


@lru_cache
def get_settings() -> Settings:
    return Settings()
