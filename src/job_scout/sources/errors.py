"""Errors raised when fetching a source fails, typed for the `source_runs` log."""

from typing import Literal

# Mirrors the run_error_type enum in db/schema.sql; the database rejects anything else too.
RunErrorType = Literal["http_error", "blocked", "timeout", "network", "bad_response", "other"]


class FetchError(Exception):
    """Fetching a whole source failed.

    Attributes:
        error_type: The category, stored in `source_runs.error_type`.
        reason: The readable reason, stored in `source_runs.error`.
    """

    def __init__(self, error_type: RunErrorType, reason: str) -> None:
        """Create the error from its category and a readable reason."""
        super().__init__(reason)
        self.error_type = error_type
        self.reason = reason
