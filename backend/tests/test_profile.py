from __future__ import annotations

import pytest

from dmvma_intel.profile import ProfileMissing, load_profile

from .synthetic import PROFILE_TOML


def test_synthetic_profile_loads(tmp_path) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(PROFILE_TOML, encoding="utf-8")
    profile = load_profile(path)
    assert profile.approved is False  # drafts are unapproved by default
    assert len(profile.capabilities) == 8


def test_profile_must_cover_every_capability_area(tmp_path) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(PROFILE_TOML.replace("[capabilities.partnerships]", "[capabilities.other]"),
                    encoding="utf-8")
    with pytest.raises(ValueError, match="partnerships"):
        load_profile(path)


def test_missing_profile_has_actionable_error(tmp_path) -> None:
    with pytest.raises(ProfileMissing, match="kept out of git"):
        load_profile(tmp_path / "nope.toml")
