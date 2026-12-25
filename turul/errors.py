"""Failures that are safe to show, store and log.

Messages are written by Turul. They never contain upstream response bodies,
credentials, source text or model output.
"""


class TurulError(Exception):
    code = "internal"
    status = 500

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class Invalid(TurulError):
    code = "invalid"
    status = 422


class Unauthenticated(TurulError):
    code = "unauthenticated"
    status = 401


class Denied(TurulError):
    code = "denied"
    status = 403


class Refused(Denied):
    """A provider no longer accepts a linked account. Only its owner can repair that."""

    code = "account_refused"

    def __init__(
        self,
        message: str = "the linked account was not accepted; link it again",
        code: str | None = None,
    ):
        super().__init__(message, code)


class NotFound(TurulError):
    code = "not_found"
    status = 404


class Conflict(TurulError):
    code = "conflict"
    status = 409


class Expired(TurulError):
    code = "expired"
    status = 410


class Unavailable(TurulError):
    """An upstream could not answer, so access or content is unknown."""

    code = "unavailable"
    status = 503


class TooLarge(Unavailable):
    code = "too_large"


class PrivacyViolation(TurulError):
    code = "privacy_rejected"
    status = 500
