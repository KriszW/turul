"""The only path to a model. It accepts sealed dossiers and returns closed answers."""

from .adapters import check_models, open_model
from .gateway import Answer, Gateway
from .ledger import Ledger
from .types import Completion, Malformed, ModelAdapter, ModelError, Rejected, Usage

__all__ = [
    "Answer",
    "Completion",
    "Gateway",
    "Ledger",
    "Malformed",
    "ModelAdapter",
    "ModelError",
    "Rejected",
    "Usage",
    "check_models",
    "open_model",
]
