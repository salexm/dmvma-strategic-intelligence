"""Application configuration.

Two sources, deliberately separated:
- ``Settings``: environment variables / ``.env`` (secrets, DB URL, safety flags).
- ``AppConfig``: ``config/settings.toml`` (non-secret limits, models, pricing).

Secrets are ``SecretStr`` so they never appear in ``repr()``, logs, or tracebacks.
"""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "settings.toml"
DEV_DATABASE_URL = "postgresql+pg8000://dmvma:dmvma@localhost:5433/dmvma"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: SecretStr = SecretStr(DEV_DATABASE_URL)

    openai_api_key: SecretStr | None = None
    firecrawl_api_key: SecretStr | None = None

    # External-processing gate. False means only public data (org names, public URLs,
    # scraped public pages) may be sent to external AI services. Turning this on
    # requires written DMVMA authorization; redaction alone is not authorization.
    allow_internal_text_to_openai: bool = False

    def secret_values(self) -> list[str]:
        """Raw secret strings, used only by the log redactor to mask them."""
        values = [s.get_secret_value() for s in (self.openai_api_key, self.firecrawl_api_key) if s]
        return [v for v in values if len(v) >= 8]


class BudgetConfig(BaseModel):
    max_orgs_per_run: int = Field(ge=1)
    max_pages_per_org: int = Field(ge=1)
    max_firecrawl_credits_per_run: float = Field(ge=0)
    max_openai_usd_per_run: float = Field(ge=0)
    max_openai_calls_per_run: int = Field(ge=0)
    safety_margin: float = Field(ge=0, le=1)
    max_retries: int = Field(ge=0, le=5)


class HttpConfig(BaseModel):
    timeout_seconds: float = Field(gt=0)
    backoff_base_seconds: float = Field(gt=0)
    max_concurrency: int = Field(ge=1, le=8)


class ModelsConfig(BaseModel):
    embedding: str
    extraction: str
    judge: str
    recommendation: str
    max_input_chars_per_page: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)


class TokenPrice(BaseModel):
    input: float = Field(ge=0)   # USD per 1M input tokens
    output: float = Field(ge=0)  # USD per 1M output tokens


class FirecrawlCredits(BaseModel):
    scrape: float = Field(ge=0)
    map: float = Field(ge=0)
    search_per_10_results: float = Field(ge=0)


class AppConfig(BaseModel):
    budget: BudgetConfig
    http: HttpConfig
    models: ModelsConfig
    pricing: dict[str, TokenPrice]
    firecrawl_credits: FirecrawlCredits


def load_app_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    with path.open("rb") as fh:
        return AppConfig.model_validate(tomllib.load(fh))


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_app_config() -> AppConfig:
    return load_app_config()
