"""Shared HTTP call for API sources: one GET, with every failure typed as a `FetchError`."""

from typing import Any

import httpx

from job_scout.sources.errors import FetchError

# Says who we are, without personal details, so a site can tell us apart from other bots.
USER_AGENT = "job-scout/0.1 (personal job search tool)"
TIMEOUT_SECONDS = 20.0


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
        response = client.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
            follow_redirects=True,
        )
    except httpx.TimeoutException as error:
        # TimeoutException is a kind of TransportError, so it has to be caught first.
        raise FetchError("timeout", f"timeout after {TIMEOUT_SECONDS:g}s fetching {url}") from error
    except httpx.TransportError as error:
        raise FetchError("network", f"{type(error).__name__} fetching {url}: {error}") from error
    except httpx.HTTPError as error:
        raise FetchError("other", f"{type(error).__name__} fetching {url}: {error}") from error

    host = response.url.host
    if response.status_code in (403, 429):
        raise FetchError("blocked", f"HTTP {response.status_code} from {host}")
    if response.status_code >= 400:
        raise FetchError("http_error", f"HTTP {response.status_code} from {host}")
    try:
        return response.json()
    except ValueError as error:
        raise FetchError("bad_response", f"response from {host} is not valid JSON") from error
