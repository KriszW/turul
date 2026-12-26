"""Creates the configured adapter for a model."""

from __future__ import annotations

from ..contracts import BearerCredential, Credential
from ..errors import Denied, Invalid
from ..settings import Settings, key_file
from ..workspace import Context, ModelFile
from .claude import ENDPOINT, ClaudeAdapter
from .copilot import CopilotAdapter
from .types import ModelAdapter


def operator_key(settings: Settings, name: str) -> str:
    """A model key supplied by the operator as a file, such as a mounted secret."""
    return key_file(settings.secrets, "TURUL_SECRETS", name, f"the key of model '{name}'")


def open_model(
    settings: Settings, name: str, model: ModelFile, credential: Credential | None = None
) -> ModelAdapter:
    """``credential`` is the review owner's own account, for models that use one."""
    if model.credential == "user":
        if not isinstance(credential, BearerCredential):
            raise Denied(f"link an account for '{name}' first", "account_not_linked")
        key = credential.token.get_secret_value()
    else:
        key = operator_key(settings, name)
    if model.sdk == "anthropic":
        return ClaudeAdapter(settings, model, key)
    return CopilotAdapter(settings, model, key)


def check_models(settings: Settings, context: Context) -> None:
    """Fail at startup rather than in the middle of a review."""
    for name, model in context.models.items():
        if model.credential == "operator":
            operator_key(settings, name)
        if model.sdk == "anthropic" and not model.endpoint:
            settings.check_origin(ENDPOINT)
        if model.sdk == "copilot" and settings.production and not settings.copilot_isolated:
            raise Invalid(
                f"model '{name}' starts the Copilot runtime. Isolate the worker's network "
                "and set TURUL_COPILOT_ISOLATED=true"
            )
