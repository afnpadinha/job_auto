"""Errors raised when a model call fails, so callers can fall back instead of crashing."""

from typing import Literal

LlmErrorKind = Literal[
    "missing_key",  # the API key is not set
    "timeout",
    "network",
    "rate_limited",  # HTTP 429: for a free model, the quota is used up
    "auth",  # HTTP 401 or 403: the key is wrong or not allowed
    "http_error",  # any other error status
    "bad_response",  # the answer is not the JSON we expect
    "other",
]


class LlmError(Exception):
    """A model call failed.

    Attributes:
        kind: What failed. A caller usually only needs to tell `rate_limited` (stop calling
            for now) from the rest (skip this one).
        reason: A readable description, safe to log.
    """

    def __init__(self, kind: LlmErrorKind, reason: str) -> None:
        """Create the error from its kind and a readable reason."""
        super().__init__(reason)
        self.kind = kind
        self.reason = reason
