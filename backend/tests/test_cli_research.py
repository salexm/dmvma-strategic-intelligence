"""CLI `research`: dry-run default, live-run gates, and the live path end-to-end with fakes.

Real clients are replaced by fakes, the profile and settings are synthetic, and reports go
to a temporary directory — this test never reads `.env`, `private/` or the network.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from dmvma_intel import cli, firecrawl_client, openai_client, robots
from dmvma_intel.clients import FakeFirecrawl, FakeOpenAI
from dmvma_intel.config import Settings
from dmvma_intel.db import session_scope
from dmvma_intel.models import Organization, RankingResult, ResearchRun, UsageRecord
from dmvma_intel.normalize import normalize_name

pytestmark = pytest.mark.integration
SITES = {"https://alpha.example.org": "Alpha Music Network",
         "https://beta.example.org": "Beta Songwriters Guild"}
REF = "https://reference.example.org"


class ClosingFakeFirecrawl(FakeFirecrawl):
    def close(self) -> None:
        pass


class ClosingFakeOpenAI(FakeOpenAI):
    def close(self) -> None:
        pass


@pytest.fixture
def cli_env(db, tmp_path, monkeypatch, clean_env):
    with session_scope(db) as s:
        for url, name in SITES.items():
            s.add(Organization(canonical_name=name, normalized_name=normalize_name(name),
                               website_url=url, geo_scope="dmv", is_shortlisted=True,
                               relevance_score=2.0, mission="Nonprofit music network",
                               audience="musicians"))
        s.add(Organization(canonical_name="DMV Music Alliance",
                           normalized_name="dmv music alliance", website_url=REF,
                           is_reference=True, geo_scope="dmv"))
    profile = SimpleNamespace(approved=False, provisional_pilot_candidates=list(SITES.values()),
                              pilot_first_alternate=None)
    settings = Settings(_env_file=None, firecrawl_api_key=SecretStr("fc-" + "x" * 24),
                        openai_api_key=SecretStr("sk-" + "y" * 24))
    pages = {u: f"Welcome to {n}. We support local musicians with monthly workshops."
             for u, n in SITES.items()} | {
        REF: "A regional music alliance connecting local musicians with resources."}
    constructed: list[str] = []

    def fake_fc(*args, **kwargs):
        constructed.append("firecrawl")
        return ClosingFakeFirecrawl(pages, site_urls={u: [] for u in pages})

    def fake_oa(*args, **kwargs):
        constructed.append("openai")
        return ClosingFakeOpenAI(dims=8)

    monkeypatch.setattr(cli, "make_engine", lambda: db)
    monkeypatch.setattr(cli, "load_profile", lambda: profile)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    monkeypatch.setattr(firecrawl_client, "FirecrawlClient", fake_fc)
    monkeypatch.setattr(openai_client, "OpenAIClient", fake_oa)
    monkeypatch.setattr(robots, "http_fetcher", lambda *a, **k: robots.allow_all_fetcher)
    return SimpleNamespace(db=db, profile=profile, constructed=constructed, tmp=tmp_path)


def _runs(db) -> list[ResearchRun]:
    with session_scope(db) as s:
        return list(s.scalars(select(ResearchRun).order_by(ResearchRun.id)))


def test_default_is_a_dry_run_with_recorded_plan(cli_env, capsys) -> None:
    cli.main(["research", "--preset", "A"])
    out = capsys.readouterr().out
    assert "DRY RUN only" in out and "FITS" in out
    assert cli_env.constructed == []  # no client was even created
    (run,) = _runs(cli_env.db)
    assert run.dry_run and run.counts["plan"]["firecrawl_credits"] == 3 * (1 + 2)
    assert list(cli_env.tmp.glob("research_run_*_dry.json"))


def test_live_run_refused_when_profile_not_approved(cli_env) -> None:
    with pytest.raises(SystemExit, match="not approved"):
        cli.main(["research", "--preset", "A", "--live"])
    assert cli_env.constructed == []


def test_live_run_refused_when_plan_exceeds_caps_with_margin(cli_env) -> None:
    cli_env.profile.approved = True
    with pytest.raises(SystemExit, match="does not fit"):
        cli.main(["research", "--preset", "A", "--live", "--max-credits", "9"])  # 9×1.15 > 9
    assert cli_env.constructed == []


def test_caps_cannot_exceed_settings_ceiling(cli_env) -> None:
    with pytest.raises(SystemExit, match="ceiling"):
        cli.main(["research", "--preset", "A", "--max-credits", "100000"])


def test_live_path_end_to_end_with_fakes(cli_env, capsys) -> None:
    cli_env.profile.approved = True
    cli.main(["research", "--preset", "A", "--live"])
    assert cli_env.constructed == ["firecrawl", "openai"]
    (run,) = _runs(cli_env.db)
    assert not run.dry_run and run.status == "succeeded", run.error
    assert run.counts["spent"]["firecrawl_credits"] == 6  # 3 maps + 3 homepages
    with session_scope(cli_env.db) as s:
        assert s.scalar(select(func.count()).select_from(RankingResult)) == 2
        assert s.scalar(select(func.count()).select_from(UsageRecord)
                        .where(UsageRecord.run_id == run.id)) >= 7

    cli.main(["research", "--preset", "A", "--live"])  # second run: everything cached
    second = _runs(cli_env.db)[-1]
    assert second.counts["spent"]["firecrawl_credits"] == 0
    assert second.counts["cache_hit_rate"] == 1.0
    assert "succeeded" in capsys.readouterr().out
