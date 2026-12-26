import shutil
from pathlib import Path

import pytest

from tests.conftest import BASE
from turul.errors import Invalid
from turul.identity import Grants
from turul.settings import Settings, origin
from turul.workspace import load_context

LAB = Path(__file__).parent.parent / "lab" / "context"


@pytest.fixture
def folder(tmp_path):
    target = tmp_path / "context"
    shutil.copytree(LAB, target)
    for path in target.rglob("*.yaml"):
        path.write_text(path.read_text("utf-8").replace("https://localhost:9443", BASE), "utf-8")
    return target


def allow(url):
    return url


def test_the_lab_context_composes_and_has_a_stable_revision(folder):
    context = load_context(folder, allow, production=True)
    names = {"backend", "company", "frontend", "operations", "rules-only"}
    assert set(context.profiles) == names
    assert "orders" in context.profile_providers("backend")
    models = {name: profile.model for name, profile in context.profiles.items()}
    assert models["operations"] == "personal" and models["rules-only"] is None
    assert load_context(folder, allow, production=True).revision == context.revision
    marker = folder / "profiles" / "frontend.yaml"
    marker.write_text(marker.read_text("utf-8") + "exclude: ['vendor/**']\n", "utf-8")
    assert load_context(folder, allow, production=True).revision != context.revision


def test_a_document_provider_adds_its_source_to_the_required_grants(folder):
    (folder / "profiles" / "docs-only.yaml").write_text("providers: [docs, storefront]\n", "utf-8")
    context = load_context(folder, allow, production=True)
    assert context.profile_providers("docs-only") == ["docs", "storefront", "orders"]


PAGE = f"page_url: {BASE}/page, token_url: {BASE}/token, client_id: x"
GITHUB = f"kind: github\noptions: {{endpoint: {BASE}, repository: shop/orders}}\nsign_in: "


@pytest.mark.parametrize(
    ("path", "text", "message"),
    [
        ("turul.yaml", "version: 2\nname: shop\n", "version"),
        ("providers/orders.yaml", "kind: nonsense\n", "unknown provider kind"),
        ("providers/orders.yaml", "kind: github\nkind: gitlab\n", "repeats a key"),
        ("providers/orders.yaml", "kind: github\noptions: {token: abc}\n", "endpoint"),
        ("providers/Orders.yaml", "kind: github\n", "lowercase"),
        ("providers/orders.yml", "kind: github\n", "defined twice"),
        ("providers/orders.yaml", "kind: git\noptions: {path: /srv}\n", "development only"),
        ("providers/orders.yaml", "a: &x {b: 1}\nc: {<<: *x}\n", "merge keys"),
        ("providers/orders.yaml", "kind: !!python/object:os.system x\n", "not valid YAML"),
        ("profiles/backend.yaml", "providers: [missing]\n", "unknown provider"),
        ("profiles/backend.yaml", "providers: []\n", "at least 1"),
        ("profiles/backend.yaml", "model: primary\n", "providers"),
        ("profiles/backend.yaml", "providers: [orders, orders]\n", "twice"),
        ("profiles/backend.yaml", "providers: [primary]\n", "unknown provider"),
        ("profiles/backend.yaml", "providers: [orders]\nmodel: nobody\n", "unknown model"),
        ("profiles/backend.yaml", "providers: [orders]\nallow: everything\n", "allow"),
        ("profiles/backend.yaml", "providers: [orders]\nexamples: ['  ']\n", "at least 1"),
        ("profiles/backend.yaml", 'providers: [orders]\nexamples: ["a\\nb"]\n', "pattern"),
        ("profiles/backend.yaml", "providers: [orders]\nexamples: [a, b, c, d, e, f, g]\n", "6"),
        ("providers/orders.yaml", GITHUB + "{token_url: x, client_id: x}\n", "either"),
        ("providers/orders.yaml", GITHUB + f"{{{PAGE}, device_url: x}}\n", "either"),
        ("providers/orders.yaml", GITHUB + f"{{{PAGE}, client_secret: abc}}\n", "client_secret"),
        ("providers/docs.yaml", "kind: markdown\noptions: {source: tickets}\n", "unknown source"),
        ("models/orders.yaml", "sdk: anthropic\nmodel: x\n", "both a provider and a model"),
        ("models/primary.yaml", "sdk: shell\nmodel: x\n", "sdk"),
    ],
)
def test_invalid_definitions_are_rejected_with_their_location(folder, path, text, message):
    target = folder / path
    if path == "providers/Orders.yaml":
        (folder / "providers" / "orders.yaml").unlink()
    target.write_text(text, "utf-8")
    with pytest.raises(Invalid) as error:
        load_context(folder, allow, production=True)
    assert message in error.value.message


def test_the_page_of_a_sign_in_passes_the_origin_guard(folder):
    """People are sent there, so a shared file must not lead them somewhere else."""
    path = folder / "providers" / "campaigns.yaml"
    text = path.read_text("utf-8").replace(f"{BASE}/accounts/gmail/page", "https://evil.example/")
    path.write_text(text, "utf-8")

    def refuse(url):
        if origin(url) != BASE:
            raise Invalid(f"{origin(url)} is refused")
        return url

    with pytest.raises(Invalid) as error:
        load_context(folder, refuse, production=True)
    assert "providers/campaigns: https://evil.example is refused" in error.value.message


def test_every_endpoint_passes_the_origin_guard(folder):
    settings = Settings.from_env(
        {
            "TURUL_MODE": "production",
            "TURUL_POSTGRES": "x",
            "TURUL_MONGO": "x",
            "TURUL_CONTEXT": str(folder),
            "TURUL_GRANTS": "x",
            "TURUL_VAULT_KEY_FILE": "x",
            "TURUL_OIDC_ISSUER": "https://login.example",
            "TURUL_OIDC_AUDIENCE": "turul",
            "TURUL_ALLOWED_ORIGINS": "https://login.example",
        }
    )
    with pytest.raises(Invalid) as error:
        load_context(folder, settings.check_origin, production=True)
    assert "is not HTTPS" in error.value.message


def test_the_example_context_is_valid_and_every_missing_origin_is_listed():
    examples = LAB.parent.parent / "examples"
    seen = set()
    context = load_context(examples / "context", lambda url: seen.add(origin(url)) or url, True)
    granted = Grants(examples / "grants.yaml").load()
    for grant in granted.grants:
        for profile in grant.profiles:
            assert {*context.profile_providers(profile)} <= {*grant.providers}
    assert {profile for grant in granted.grants for profile in grant.profiles} == {
        *context.profiles
    }

    def refuse(url):
        raise Invalid(f"{origin(url)} is refused")

    with pytest.raises(Invalid) as error:
        load_context(examples / "context", refuse, True)
    lines = error.value.message.splitlines()
    assert len(lines) == len(seen) and all(any(item in line for line in lines) for item in seen)
    assert any("providers/orders: https://github.com is refused" in line for line in lines)
