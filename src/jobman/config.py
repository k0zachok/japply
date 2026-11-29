"""Runtime settings from the environment and an optional `.env` file."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    jobman_contact_url: str = "https://github.com/k0zachok/japply"
    jobman_http_timeout_s: float = 30.0
