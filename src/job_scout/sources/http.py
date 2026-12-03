"""The HTTP call for API sources: one GET, with every failure typed as a `FetchError`."""

from typing import Any

import httpx

from job_scout.http import HttpError, request_json
from job_scout.sources.errors import FetchError, RunErrorType


def get_json(client: httpx.Client, url: str, params: dict[str, Any] | None = None) -> Any:
    """GET a URL and decode its JSON.

    Args:
        client: The HTTP client to use. Tests pass one with a fake transport.
        url: The URL to fetch.
        params: Optional query parameters.

    Returns:
        The decoded JSON.

    Raises:
        FetchError: If the request fails, the status is an error, or the body is not JSON.
            The error type says which: timeout, network, blocked (403 or 429),
            http_error (any other 4xx or 5xx), bad_response or other.
    """
    try:
        return request_json(client, "GET", url, params=params)
    except HttpError as error:
        raise FetchError(_run_error_type(error), error.reason) from error


def _run_error_type(error: HttpError) -> RunErrorType:
    """Map a failed call to the category stored in `source_runs.error_type`."""
    if error.kind == "status":
        # A site that refuses us or tells us to slow down is blocking us.
        return "blocked" if error.status in (403, 429) else "http_error"
    return error.kind
