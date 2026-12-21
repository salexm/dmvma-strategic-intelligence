"""CLI flow for Phase 4 with fakes: dry run by default, live gates, extract -> assess ->
review-export. Synthetic profile, settings and data; reports go to a temp directory."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from dmvma_intel import cli, openai_client
from dmvma_intel.clients import FakeFirecrawl, FakeOpenAI
from dmvma_intel.config import Settings
from dmvma_intel.db import session_scope
from dmvma_intel.models import Extraction, Finding, ResearchRun

from .test_phase4_db import PAGES, R, _judge, handler
from .test_research_db import Clock, _runner, _targets, world  # noqa: F401

pytestmark = pytest.mark.integration


class ClosingFake(FakeOpenAI):
    def close(self) -> None:
        pass


@pytest.fixture
def env(db, world, tmp_path, monkeypatch, clean_env):  # noqa: F811
    _runner(db, FakeFirecrawl(dict(PAGES), site_urls={R: [f"{R}/about", f"{R}/programs"]}),
            Clock(), pages=3).run(_targets(world, "river"))
    profile = SimpleNamespace(
        approved=False, provisional_pilot_candidates=["Riverbend Music Alliance"],
        pilot_first_alternate=None, mission_summary="Synthetic confidential mission line for "
        "testing the outbound guard only.", reference_text="", operating_model="",
        constraints=[], strategic_implications=[], capabilities={})
    settings = Settings(_env_file=None, openai_api_key=SecretStr("sk-" + "y" * 24))
    created: list[str] = []

    def fake_client(*args, **kwargs):
        created.append("openai")
        return ClosingFake(parse_handler=lambda u, s: (handler if "UNTRUSTED_PAGE" in u
                                                       else _judge)(u, s))

    monkeypatch.setattr(cli, "make_engine", lambda: db)
    monkeypatch.setattr(cli, "load_profile", lambda: profile)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "REPORTS", tmp_path)
    monkeypatch.setattr(cli, "REVIEW_DIR", tmp_path / "review")
    monkeypatch.setattr(openai_client, "OpenAIClient", fake_client)
    return SimpleNamespace(db=db, profile=profile, created=created, tmp=tmp_path)


def _count(db, model) -> int:
    with session_scope(db) as s:
        return s.scalar(select(func.count()).select_from(model))


def test_extract_defaults_to_dry_run(env, capsys) -> None:
    cli.main(["extract"])
    out = capsys.readouterr().out
    assert "DRY RUN only" in out and "FITS" in out and env.created == []
    assert _count(env.db, Extraction) == 0
    with session_scope(env.db) as s:
        run = s.scalars(select(ResearchRun).where(ResearchRun.kind == "extraction")).one()
        assert run.dry_run and run.counts["report"]["planned"] == 3


def test_live_extraction_refused_without_profile_approval(env) -> None:
    with pytest.raises(SystemExit, match="not approved"):
        cli.main(["extract", "--live"])
    assert env.created == []


def test_live_flow_with_fakes(env, capsys) -> None:
    env.profile.approved = True
    cli.main(["extract", "--live"])
    cli.main(["assess", "--live"])
    cli.main(["review-export"])
    cli.main(["findings-summary"])
    out = capsys.readouterr().out
    assert env.created == ["openai", "openai"]
    assert _count(env.db, Finding) == 6
    with session_scope(env.db) as s:
        runs = {r.kind: r for r in s.scalars(select(ResearchRun).where(
            ResearchRun.dry_run.is_(False)))}
    assert runs["extraction"].status == "succeeded" and runs["verification"].status == "succeeded"
    assert runs["extraction"].counts["spent"]["openai_usd"] > 0
    assert list((env.tmp / "review").glob("findings_review_*.csv"))
    assert "by_area" in out
