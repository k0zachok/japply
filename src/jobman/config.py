"""Runtime settings from the environment and an optional `.env` file."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    jobman_contact_url: str = "https://github.com/k0zachok/japply"
    jobman_http_timeout_s: float = 30.0
    jobman_rate_limit_per_s: float = Field(default=1.0, gt=0)  # per host group
    jobman_rate_limit_burst: int = Field(default=2, ge=1)
