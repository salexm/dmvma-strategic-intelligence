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
RESEARCH_CONFIG_PATH = REPO_ROOT / "config" / "research.toml"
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
    max_orgs_per_validation_run: int = Field(ge=1)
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
    output: float = Field(ge=0)  # USD per 1M output tokens (reasoning tokens included)
    cached_input: float | None = Field(default=None, ge=0)  # None = billed as input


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


# --- Phase 3 research configuration (config/research.toml) ----------------------------------


class CacheConfig(BaseModel):
    map_ttl_days: float = Field(gt=0)
    page_ttl_days: float = Field(gt=0)


class FirecrawlConfig(BaseModel):
    base_url: str
    map_limit: int = Field(ge=1, le=100_000)
    only_main_content: bool
    max_age_ms: int = Field(ge=0)
    disable_pdf_parsing: bool
    max_stored_chars: int = Field(gt=0)


class RobotsConfig(BaseModel):
    agents: list[str]
    user_agent: str
    max_crawl_delay_seconds: float = Field(ge=0)


class PageType(BaseModel):
    weight: float
    terms: list[str]


class PageSelectionConfig(BaseModel):
    max_per_type: int = Field(ge=1)
    depth_penalty: float = Field(ge=0)
    title_bonus: float = Field(ge=0)
    dated_path_penalty: float = Field(ge=0)
    min_score: float
    max_slug_tokens: int = Field(ge=1)
    article_slug_tokens: int = Field(ge=2)
    article_penalty: float = Field(ge=0)
    parent_match_penalty: float = Field(ge=0)
    news_parents: list[str]
    exclude_pdf: bool
    excluded_extensions: list[str]
    excluded_segments: list[str]
    translation_prefixes: list[str]
    types: dict[str, PageType]


class DetectionConfig(BaseModel):
    parked_markers: list[str]
    placeholder_markers: list[str]
    placeholder_max_chars: int = Field(ge=0)
    historical_markers: list[str]


class EmbeddingConfig(BaseModel):
    prep_version: str
    pages_per_org: int = Field(ge=1)
    chars_per_token: float = Field(gt=0)
    max_chunk_tokens: int = Field(gt=0, le=8000)
    max_chunks_per_org: int = Field(ge=1)
    min_line_words: int = Field(ge=0)
    max_request_inputs: int = Field(ge=1, le=2048)
    max_request_tokens: int = Field(ge=1, le=300_000)


class HybridConfig(BaseModel):
    version: str
    semantic_weight: float = Field(ge=0)
    cosine_thresholds: tuple[float, float, float]


class RunPreset(BaseModel):
    kind: Literal["shortlist_validation", "research"]
    description: str
    orgs: Literal["shortlist", "pilot", "list"]  # list = names given with --org
    include_reference: bool
    pages_per_org: int = Field(ge=1)
    max_firecrawl_credits: float = Field(ge=0)
    max_openai_usd: float = Field(ge=0)
    max_openai_calls: int = Field(ge=0)
    embeddings: bool


class ResearchConfig(BaseModel):
    version: str
    cache: CacheConfig
    firecrawl: FirecrawlConfig
    robots: RobotsConfig
    page_selection: PageSelectionConfig
    detection: DetectionConfig
    embedding: EmbeddingConfig
    hybrid: HybridConfig
    runs: dict[str, RunPreset]


# --- Phase 4 extraction configuration (config/extraction.toml) ------------------------------

EXTRACTION_CONFIG_PATH = REPO_ROOT / "config" / "extraction.toml"
ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]


class ExtractionStepConfig(BaseModel):
    prompt_version: str
    schema_version: str
    text_version: str
    reasoning_effort: ReasoningEffort
    max_output_tokens: int = Field(gt=0, le=128_000)
    max_chunk_chars: int = Field(gt=1000)
    max_findings_per_chunk: int = Field(ge=1, le=50)
    chars_per_token: float = Field(gt=0)
    prompt_overhead_tokens: int = Field(ge=0)
    exclude_page_terms: list[str]


class StageAConfig(BaseModel):
    min_excerpt_chars: int = Field(ge=1)
    max_excerpt_chars: int = Field(gt=0)
    max_claim_chars: int = Field(gt=0)
    fuzzy_min_ratio: float = Field(gt=0, le=1)
    injection_patterns: list[str]


class VerificationConfig(BaseModel):
    prompt_version: str
    reasoning_effort: ReasoningEffort
    max_output_tokens: int = Field(gt=0, le=128_000)
    batch_size: int = Field(ge=1, le=50)
    context_chars: int = Field(ge=0)
    prompt_overhead_tokens: int = Field(ge=0)


class LlmRunPreset(BaseModel):
    description: str
    max_openai_usd: float = Field(ge=0)
    max_openai_calls: int = Field(ge=0)


class ExtractionConfig(BaseModel):
    version: str
    extraction: ExtractionStepConfig
    stage_a: StageAConfig
    verification: VerificationConfig
    runs: dict[str, LlmRunPreset]


def load_extraction_config(path: Path = EXTRACTION_CONFIG_PATH) -> ExtractionConfig:
    with path.open("rb") as fh:
        return ExtractionConfig.model_validate(tomllib.load(fh))


def load_research_config(path: Path = RESEARCH_CONFIG_PATH) -> ResearchConfig:
    with path.open("rb") as fh:
        return ResearchConfig.model_validate(tomllib.load(fh))


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_app_config() -> AppConfig:
    return load_app_config()
