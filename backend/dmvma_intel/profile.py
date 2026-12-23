"""DMVMA reference profile: schema + loader.

The schema is public; the *content* is confidential and lives only in the gitignored
``private/dmvma_profile.toml`` (drafted from the internal baseline with an AI coding
assistant and approved by the project owner). Under the external-processing gate it is used
locally only.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from dmvma_intel.config import REPO_ROOT
from dmvma_intel.models import CAPABILITY_AREAS

PRIVATE_DIR = REPO_ROOT / "private"
DEFAULT_PROFILE_PATH = PRIVATE_DIR / "dmvma_profile.toml"

ImplStatus = Literal["implemented", "historical", "under_development", "planned", "unverified"]


class CapabilityItem(BaseModel):
    name: str
    status: ImplStatus
    note: str = ""


class Capability(BaseModel):
    summary: str
    items: list[CapabilityItem] = Field(default_factory=list)
    baseline_ref: str = ""


class DmvmaProfile(BaseModel):
    version: str
    approved: bool = False
    organization: str
    public_website: str | None = None
    home_geo_scope: Literal["dmv"] = "dmv"
    service_area: str
    mission_summary: str
    audiences: list[str]
    operating_model: str
    scale: Literal["small", "medium", "large"]
    # Local-only reference text for the keyword baseline (never sent externally by default).
    reference_text: str
    capabilities: dict[str, Capability]
    constraints: list[str] = Field(default_factory=list)
    strategic_implications: list[str] = Field(default_factory=list)
    provisional_pilot_candidates: list[str] = Field(default_factory=list)
    pilot_first_alternate: str | None = None

    @model_validator(mode="after")
    def _covers_all_capability_areas(self) -> DmvmaProfile:
        missing = set(CAPABILITY_AREAS) - set(self.capabilities)
        unknown = set(self.capabilities) - set(CAPABILITY_AREAS)
        if missing or unknown:
            raise ValueError(
                f"capability areas missing={sorted(missing)} unknown={sorted(unknown)}"
            )
        return self


class ProfileMissing(FileNotFoundError):
    pass


def load_profile(path: Path = DEFAULT_PROFILE_PATH) -> DmvmaProfile:
    if not path.exists():
        raise ProfileMissing(
            f"{path} not found. The DMVMA profile is confidential and kept out of git; "
            "create it from the approved draft."
        )
    with path.open("rb") as fh:
        return DmvmaProfile.model_validate(tomllib.load(fh))
