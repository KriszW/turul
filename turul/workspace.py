"""Engineering Context as Code: a reviewed directory of providers, profiles and models."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, TypeAdapter, ValidationError, model_validator

from .contracts import Contract, Slug
from .errors import Invalid
from .providers import provider_kinds
from .providers.sdk import Options, Provider, SourceProvider

MAX_FILE = 256_000


class Workspace(Contract):
    version: Literal[1]
    name: Slug


class SignInFile(Contract):
    """An application registered with the provider, through which people link accounts."""

    # Where to get a code, which is then typed on any device.
    device_url: str | None = None
    # The page itself, for providers that only answer the computer where it was opened.
    page_url: str | None = None
    token_url: str
    client_id: str
    # The operator keeps it apart from this file, see ``Settings.sign_in_secrets``.
    needs_secret: bool = False
    scope: str = ""

    @model_validator(mode="after")
    def _one_way(self) -> SignInFile:
        if bool(self.device_url) == bool(self.page_url):
            raise ValueError("set either device_url or page_url")
        return self


class ProviderFile(Contract):
    kind: str
    description: str = Field(default="", max_length=300)
    options: dict[str, Any] = Field(default_factory=dict)
    sign_in: SignInFile | None = None
    # Whether models and coding agents may be shown anything from it, after the tokenizer.
    models: bool = True


class Pricing(Contract):
    """USD per million tokens. Used only to annotate the ledger."""

    input: float | None = Field(default=None, ge=0)
    output: float | None = Field(default=None, ge=0)
    cache_read: float | None = Field(default=None, ge=0)
    cache_write: float | None = Field(default=None, ge=0)


class ModelFile(Contract):
    sdk: Literal["anthropic", "copilot"]
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}$")
    credential: Literal["operator", "user"] = "operator"
    endpoint: str | None = None
    max_output_tokens: int = Field(default=8000, ge=500, le=64_000)
    # How much one request may say. A question keeps the best evidence that fits.
    max_input_characters: int = Field(default=400_000, ge=50_000, le=4_000_000)
    effort: Literal["low", "medium", "high"] | None = None
    pricing: Pricing | None = None


class ProfileFile(Contract):
    description: str = Field(default="", max_length=300)
    source: Slug
    related: list[Slug] = Field(default_factory=list, max_length=20)
    context: list[Slug] = Field(default_factory=list, max_length=20)
    reviewers: list[Slug] = Field(default_factory=list, max_length=5)
    verifier: Slug | None = None
    # Answers questions. Without one the profile only finds things.
    model: Slug | None = None
    exclude: list[str] = Field(default_factory=list, max_length=100)


class ProviderDefinition(Contract):
    name: Slug
    kind: str
    description: str
    options: Options
    sign_in: SignInFile | None
    models: bool = True

    @property
    def adapter(self) -> type[Provider]:
        return provider_kinds()[self.kind]


class Context(Contract):
    """An immutable, validated workspace. ``revision`` binds jobs to its content."""

    workspace: Workspace
    revision: str
    providers: dict[Slug, ProviderDefinition]
    models: dict[Slug, ModelFile]
    profiles: dict[Slug, ProfileFile]

    def binding(self, name: str) -> str:
        """Identifies what a provider name points at, so results can tell when it moves."""
        found = self.providers[name]
        target = [found.kind, found.options.model_dump(mode="json")]
        return hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()[:24]

    def profile_providers(self, name: str) -> list[str]:
        """Every provider a profile reads, including sources behind document providers."""
        profile = self.profiles[name]
        names = [profile.source, *profile.related, *profile.context]
        for item in profile.context:
            backing = getattr(self.providers[item].options, "source", None)
            if backing:
                names.append(backing)
        return list(dict.fromkeys(names))

    def profile_models(self, name: str) -> list[str]:
        profile = self.profiles[name]
        names = [*profile.reviewers, *([profile.verifier] if profile.verifier else [])]
        return list(dict.fromkeys(names))

    @property
    def names(self) -> list[str]:
        """The operator's own words, which are never personal data."""
        return [self.workspace.name, *self.providers, *self.models, *self.profiles]


class _Loader(yaml.SafeLoader):
    pass


def _unique_mapping(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            raise Invalid("YAML merge keys are not supported in context files")
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise Invalid("a context file repeats a key")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def read_yaml(path: Path) -> Any:
    # Kubernetes mounts files as links to a sibling directory. Others could leave the context.
    outside = not path.resolve().is_relative_to(path.parent.resolve())
    if outside or path.stat().st_size > MAX_FILE:
        raise Invalid(f"{path.name} links to another directory or is too large")
    try:
        return yaml.load(path.read_text("utf-8"), Loader=_Loader)  # noqa: S506
    except (yaml.YAMLError, UnicodeDecodeError):
        raise Invalid(f"{path.name} is not valid YAML") from None


def parse[M: Contract](model: type[M], data: Any, where: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as error:
        first = error.errors(include_input=False, include_url=False)[0]
        at = ".".join(str(part) for part in first["loc"]) or "file"
        raise Invalid(f"{where}: {at}: {first['msg']}") from None


def _folder(root: Path, name: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    slug = TypeAdapter(Slug)
    for path in sorted((root / name).glob("*.y*ml")):
        try:
            slug.validate_python(path.stem)
        except ValidationError:
            raise Invalid(f"{name}/{path.name}: use lowercase letters, digits and -") from None
        if path.stem in found:
            raise Invalid(f"{name}/{path.stem} is defined twice")
        found[path.stem] = read_yaml(path)
    return found


def load_context(root: Path, check_origin: Callable[[str], str], production: bool) -> Context:
    marker = root / "turul.yaml"
    if not marker.is_file():
        raise Invalid("the context directory has no turul.yaml")
    head = read_yaml(marker)
    raw = {"turul": head} | {
        kind: _folder(root, kind) for kind in ("providers", "models", "profiles")
    }
    workspace = parse(Workspace, head, "turul.yaml")

    refused: dict[str, str] = {}

    def allow(where: str, url: str) -> None:
        try:
            check_origin(url)
        except Invalid as error:
            refused.setdefault(error.message, where)

    kinds = provider_kinds()
    providers: dict[str, ProviderDefinition] = {}
    for name, data in raw["providers"].items():
        where = f"providers/{name}"
        item = parse(ProviderFile, data, where)
        adapter = kinds.get(item.kind)
        if adapter is None:
            raise Invalid(f"{where}: unknown provider kind")
        if production and not adapter.production_ready:
            raise Invalid(f"{where}: '{item.kind}' is for development only")
        options = parse(adapter.options_model, item.options, where)
        for url in adapter.endpoints(options):
            allow(where, url)
        if item.sign_in:
            page = item.sign_in.device_url or item.sign_in.page_url
            for url in (page, item.sign_in.token_url):
                allow(where, url or "")
        providers[name] = ProviderDefinition(
            name=name,
            kind=item.kind,
            description=item.description,
            options=options,
            sign_in=item.sign_in,
            models=item.models,
        )

    models = {n: parse(ModelFile, d, f"models/{n}") for n, d in raw["models"].items()}
    for name, model in models.items():
        if name in providers:
            raise Invalid(f"'{name}' names both a provider and a model")
        if model.endpoint:
            allow(f"models/{name}", model.endpoint)
    if refused:
        raise Invalid("\n  ".join(f"{where}: {message}" for message, where in refused.items()))

    profiles = {n: parse(ProfileFile, d, f"profiles/{n}") for n, d in raw["profiles"].items()}
    for name, profile in profiles.items():
        _check_profile(f"profiles/{name}", profile, providers, models)
    if not profiles:
        raise Invalid("the context directory defines no profiles")

    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str)
    return Context(
        workspace=workspace,
        revision=hashlib.sha256(canonical.encode()).hexdigest()[:24],
        providers=providers,
        models=models,
        profiles=profiles,
    )


def _check_profile(
    where: str,
    profile: ProfileFile,
    providers: dict[str, ProviderDefinition],
    models: dict[str, ModelFile],
) -> None:
    names = [profile.source, *profile.related, *profile.context]
    if len(names) != len(set(names)):
        raise Invalid(f"{where}: a provider is referenced twice")
    if len(profile.reviewers) != len(set(profile.reviewers)):
        raise Invalid(f"{where}: a reviewer is referenced twice")
    for name, wanted in [
        (profile.source, "snapshot"),
        *((item, "snapshot") for item in profile.related),
        *((item, "facts") for item in profile.context),
    ]:
        if name not in providers:
            raise Invalid(f"{where}: unknown provider '{name}'")
        if providers[name].adapter.capability != wanted:
            raise Invalid(f"{where}: '{name}' cannot be used here, it does not supply {wanted}")
    for name in profile.context:
        backing = getattr(providers[name].options, "source", None)
        if backing and (
            backing not in providers or not issubclass(providers[backing].adapter, SourceProvider)
        ):
            raise Invalid(f"{where}: '{name}' refers to an unknown source")
    for name in filter(None, [*profile.reviewers, profile.verifier, profile.model]):
        if name not in models:
            raise Invalid(f"{where}: unknown model '{name}'")
