"""Runtime settings from the environment and an optional `.env` file."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class HttpSettings(BaseSettings):
    """Settings of the HTTP layer only; commands that need no database (fixture recording) read just these."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    jobman_contact_url: str = "https://github.com/k0zachok/japply"
    jobman_http_timeout_s: float = 30.0
    jobman_rate_limit_per_s: float = Field(default=1.0, gt=0)  # per host group
    jobman_rate_limit_burst: int = Field(default=2, ge=1)


class Settings(HttpSettings):
    database_url: str
