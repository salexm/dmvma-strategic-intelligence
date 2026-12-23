"""API settings, separate from the pipeline's ``Settings`` on purpose.

Only ``API_*`` environment variables are read. The repository's ``.env`` (which holds provider
keys and the owner database URL) is never loaded here.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


def is_loopback(host: str | None) -> bool:
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="API_", extra="ignore")

    mode: Literal["internal", "demo"]  # required: there is no default environment
    database_url: SecretStr
    # PEM text of the certificate authority, for a database on another machine (demo only).
    database_ca: str | None = None
    host: str | None = None  # internal mode always uses 127.0.0.1
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=lambda: ["127.0.0.1", "localhost"])
    log_level: str = "INFO"

    # Internal mode: tokens come from the local Supabase Auth server.
    auth_issuer: str | None = None
    auth_jwks_url: str | None = None
    auth_audience: str = "authenticated"

    # Demo mode: shared synthetic data goes back to its baseline this often.
    # Read-only unless switched on: visitors can look at the review pages but not decide.
    demo_allow_reviews: bool = False
    demo_reset_minutes: int = Field(default=30, ge=1, le=1440)
    demo_requests_per_minute: int = Field(default=120, ge=1)

    @model_validator(mode="after")
    def _separate_environments(self) -> Self:
        if "*" in self.cors_origins or "*" in self.allowed_hosts:
            raise ValueError("wildcard origins or hosts are not allowed")
        if self.mode == "internal":
            if not (self.auth_issuer and self.auth_jwks_url):
                raise ValueError("internal mode needs API_AUTH_ISSUER and API_AUTH_JWKS_URL")
            local = {
                "API_DATABASE_URL": make_url(self.database_url.get_secret_value()).host,
                "API_AUTH_ISSUER": urlsplit(self.auth_issuer).hostname,
                "API_AUTH_JWKS_URL": urlsplit(self.auth_jwks_url).hostname,
                **{f"API_CORS_ORIGINS {o}": urlsplit(o).hostname for o in self.cors_origins},
                **{f"API_ALLOWED_HOSTS {h}": h for h in self.allowed_hosts},
            }
            if remote := [name for name, host in local.items() if not is_loopback(host)]:
                raise ValueError(f"internal mode is local-only; not a loopback host: {remote}")
        elif self.auth_issuer or self.auth_jwks_url:
            raise ValueError("demo mode has its own sign-in; remove the API_AUTH_* settings")
        return self


def load_api_settings() -> ApiSettings:
    """``API_ENV_FILE`` may name a local settings file; it is never guessed."""
    settings = ApiSettings(_env_file=os.environ.get("API_ENV_FILE"))
    # Render tells a service its own public name and checks its health under that name.
    if settings.mode == "demo" and (own := os.environ.get("RENDER_EXTERNAL_HOSTNAME")):
        settings.allowed_hosts.append(own)
    return settings
