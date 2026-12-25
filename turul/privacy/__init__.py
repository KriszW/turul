"""The boundary between what a person may read and what a model may receive."""

from .detect import Tokenizer, contains_sensitive
from .dossier import (
    Aliases,
    Dossier,
    ReviewAnswer,
    Sealed,
    VerifyAnswer,
    seal,
)

__all__ = [
    "Aliases",
    "Dossier",
    "ReviewAnswer",
    "Sealed",
    "Tokenizer",
    "VerifyAnswer",
    "contains_sensitive",
    "seal",
]
