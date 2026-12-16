from __future__ import annotations

from dmvma_intel.config import DEV_DATABASE_URL, Settings, load_app_config

FAKE_OPENAI_KEY = "sk-test-0000000000000000000000000000"
FAKE_FIRECRAWL_KEY = "fc-test00000000000000000000000000"


def test_external_processing_gate_defaults_to_off(settings: Settings) -> None:
    assert settings.allow_internal_text_to_openai is False


def test_database_url_defaults_to_local_dev(settings: Settings) -> None:
    assert settings.database_url.get_secret_value() == DEV_DATABASE_URL


def test_secrets_never_appear_in_repr_or_dump(clean_env) -> None:
    clean_env.setenv("OPENAI_API_KEY", FAKE_OPENAI_KEY)
    clean_env.setenv("FIRECRAWL_API_KEY", FAKE_FIRECRAWL_KEY)
    s = Settings(_env_file=None)

    for rendered in (repr(s), str(s), s.model_dump_json()):
        assert FAKE_OPENAI_KEY not in rendered
        assert FAKE_FIRECRAWL_KEY not in rendered
    # ...but the application can still read them when it actually needs them.
    assert s.openai_api_key is not None
    assert s.openai_api_key.get_secret_value() == FAKE_OPENAI_KEY


def test_gate_can_only_be_enabled_explicitly(clean_env) -> None:
    clean_env.setenv("ALLOW_INTERNAL_TEXT_TO_OPENAI", "true")
    assert Settings(_env_file=None).allow_internal_text_to_openai is True


def test_app_config_loads_with_sane_limits() -> None:
    cfg = load_app_config()
    assert cfg.budget.max_orgs_per_run == 5
    assert cfg.budget.max_pages_per_org <= 10
    assert 0 < cfg.budget.max_openai_usd_per_run <= 10


def test_every_configured_model_has_a_price() -> None:
    """BudgetGuard can't estimate cost for an unpriced model, so config must cover all."""
    cfg = load_app_config()
    models = {cfg.models.embedding, cfg.models.extraction, cfg.models.judge,
              cfg.models.recommendation}
    assert models <= set(cfg.pricing)
