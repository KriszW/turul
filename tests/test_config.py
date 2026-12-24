from hashlib import sha256

import pytest

from turul.config import Access, Context, Denied, Source


def test_composition_and_revocation(tmp_path):
    (tmp_path / "providers").mkdir()
    (tmp_path / "providers" / "api.yaml").write_text(
        "kind: github\nendpoint: https://api.github.com\noptions: {owner: shop, repo: api}"
    )
    (tmp_path / "turul.yaml").write_text("version: 1\nprofiles:\n  dev: {primary: api}")
    cfg = Context.load(tmp_path)
    acc = Access(
        accounts={
            "a": {
                "key_hash": sha256(b"client").hexdigest(),
                "profiles": ["dev"],
                "providers": {"api": "private"},
            }
        }
    )
    assert acc.identify("client") == ("a", None)
    assert "private" not in repr(acc.authorize("a", cfg, "dev"))
    with pytest.raises(Denied):
        acc.identify("other")
    with pytest.raises(Denied):
        acc.authorize("a", cfg, "admin")
    acc.accounts["a"].providers.clear()
    with pytest.raises(Denied):
        acc.authorize("a", cfg, "dev")
    acc.issuer = "https://account.example"
    with pytest.raises(Denied):
        acc.identify("client")


def test_invalid_config():
    with pytest.raises(ValueError):
        Source(kind="github", endpoint="https://user:pass@example.org")
    with pytest.raises(ValueError):
        Context(version=1, profiles={"dev": {"primary": "missing"}}, providers={})
    with pytest.raises(ValueError):
        Source(kind="github", endpoint="https://example.org", options={"token": "example"})


def test_duplicate_yaml_keys_rejected(tmp_path):
    (tmp_path / "turul.yaml").write_text("version: 1\nprofiles: {}\nprofiles: {}\nproviders: {}")
    with pytest.raises(ValueError, match="Duplicate"):
        Context.load(tmp_path)


def test_account_credentials_do_not_alias():
    user = {"key_hash": "a" * 64, "profiles": ["default"], "providers": {}}
    with pytest.raises(ValueError, match="own key"):
        Access(accounts={"a": user, "b": user})


@pytest.mark.parametrize(
    "profile",
    [
        {"primary": "issue"},
        {"primary": "app", "related": ["issue"]},
        {"primary": "app", "context": ["client"]},
    ],
)
def test_profile_requires_the_declared_capabilities(profile):
    code = {"kind": "gitlab", "endpoint": "https://git.test", "options": {"project": "app"}}
    issue = {"kind": "jira", "endpoint": "https://work.test", "options": {"issue": "AB-1"}}
    with pytest.raises(ValueError, match="capability"):
        Context(
            version=1,
            providers={"app": code, "client": code, "issue": issue},
            profiles={"dev": profile},
        )


@pytest.mark.parametrize("kind", ["unknown", "github"])
def test_unknown_or_incomplete_providers_fail_at_load(kind):
    with pytest.raises(ValueError, match="provider"):
        Context(
            version=1,
            providers={"app": {"kind": kind, "endpoint": "https://git.test"}},
            profiles={"dev": {"primary": "app"}},
        )
