from unittest.mock import Mock

import pytest

from turul.config import (
    Access,
    Context,
    Denied,
    DeploymentError,
    Model,
    Source,
    production,
    validate_deployment,
)
from turul.provision import passwords
from turul.store import Store


@pytest.fixture
def deployment(monkeypatch):
    monkeypatch.setenv("TURUL_MODE", "production")
    monkeypatch.setenv("TURUL_ALLOWED_ORIGINS", "https://identity.test,https://git.test")
    monkeypatch.delenv("TURUL_ISOLATED_COPILOT", raising=False)
    config = Context(
        version=1,
        providers={
            "app": {
                "kind": "gitlab",
                "endpoint": "https://git.test/company",
                "options": {"project": "shop"},
            }
        },
        profiles={"dev": {"primary": "app"}},
    )
    access = Access(
        issuer="https://identity.test/tenant",
        audience="turul",
        jwks="https://identity.test/keys",
        accounts={"dev": {"profiles": ["dev"], "providers": {"app": "fixture"}}},
    )
    return config, access


def test_issuer_and_audience_are_part_of_ownership(deployment):
    config, access = deployment
    owner = access.owner("dev")
    assert owner != access.owner("other")
    assert access.authorize_owner(owner, config, "dev") == access.accounts["dev"]
    for field in ("issuer", "audience"):
        changed = access.model_copy(update={field: "other"})
        with pytest.raises(Denied):
            changed.authorize_owner(owner, config, "dev")


@pytest.mark.parametrize(
    "url",
    [
        "https://identity.test.other/keys",
        "https://identity.test:9443/keys",
        "https://user@identity.test/keys",
        "https://identity.test/keys?private=value",
        "http://identity.test/keys",
    ],
)
def test_production_uses_exact_https_origins(deployment, url):
    config, access = deployment
    validate_deployment(config, access)
    access.jwks = url
    with pytest.raises(DeploymentError):
        validate_deployment(config, access)


def test_no_development_fallback_in_production(deployment, monkeypatch, tmp_path):
    config, access = deployment
    assert production()
    monkeypatch.setenv("TURUL_MODE", "prod")
    with pytest.raises(DeploymentError):
        production()
    with pytest.raises(DeploymentError, match="OIDC"):
        validate_deployment(config, Access(accounts=access.accounts))
    access.accounts["dev"].key_hash = "a" * 64
    with pytest.raises(DeploymentError, match="Static"):
        validate_deployment(config, access)
    access.accounts["dev"].key_hash = None
    config.providers["app"] = Source(kind="local-git", endpoint=str(tmp_path))
    with pytest.raises(DeploymentError, match="remote"):
        validate_deployment(config, access)


def test_inference_requires_explicit_approval(deployment, monkeypatch):
    config, access = deployment
    monkeypatch.delenv("TURUL_ANTHROPIC_URL", raising=False)
    config.models["model"] = Model(provider="anthropic", model="fixture")
    with pytest.raises(DeploymentError, match="origin"):
        validate_deployment(config, access)
    config.models["model"] = Model(provider="copilot", model="fixture")
    with pytest.raises(DeploymentError, match="isolation"):
        validate_deployment(config, access)
    monkeypatch.setenv("TURUL_ISOLATED_COPILOT", "1")
    validate_deployment(config, access)


def test_storage_credentials_are_distinct_and_safe_for_urls(monkeypatch):
    monkeypatch.setenv("TURUL_POSTGRES", f"postgresql://turul:{'b' * 64}@pg/turul")
    monkeypatch.setenv("TURUL_MONGO", f"mongodb://turul:{'a' * 64}@docs/turul")
    monkeypatch.setenv("APP_MONGO_PASSWORD", "c" * 64)
    for invalid in ("short", "a" * 64, "b" * 64, "c" * 64, "d" * 64 + "@"):
        monkeypatch.setenv("APP_PG_PASSWORD", invalid)
        with pytest.raises(ValueError):
            passwords()
    monkeypatch.setenv("APP_PG_PASSWORD", "d" * 64)
    assert passwords() == ["d" * 64, "c" * 64]


@pytest.mark.parametrize("mode", [None, "bootstrap", "unknown"])
def test_production_never_bootstraps_storage(deployment, monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("TURUL_SCHEMA", raising=False)
    else:
        monkeypatch.setenv("TURUL_SCHEMA", mode)
    mongo = Mock()
    monkeypatch.setattr("turul.store.MongoClient", mongo)
    store = Store("unused", "unused")
    with pytest.raises(DeploymentError, match="preprovisioned"):
        store.initialize()
    mongo.return_value.admin.command.assert_not_called()
