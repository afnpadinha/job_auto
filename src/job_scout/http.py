"""The one HTTP call every part of Job Scout uses: send a request, get JSON back.

Sources and LLM calls both go through `request_json`. It knows nothing about either: a
failure is an `HttpError` that says what went wrong, and the caller decides what that means
(a blocked source, an exhausted free quota).
"""

from typing import Any, Literal

import httpx

# Says who we are, without personal details, so a site can tell us apart from other bots.
USER_AGENT = "job-scout/0.1 (personal job search tool)"
TIMEOUT_SECONDS = 20.0

HttpErrorKind = Literal["timeout", "network", "status", "bad_response", "other"]


class HttpError(Exception):
    """An HTTP call failed.

    Attributes:
        kind: What failed. "status" means the server answered with an error status.
        reason: A readable description, safe to log or store.
        status: The HTTP status code when `kind` is "status", else None.
    """

    def __init__(self, kind: HttpErrorKind, reason: str, status: int | None = None) -> None:
        """Create the error from its kind, a readable reason and the status, if any."""
        super().__init__(reason)
        self.kind = kind
        self.reason = reason
        self.status = status


def request_json(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> Any:
    """Send a request and decode the JSON answer.

    Args:
        client: The HTTP client to use. Tests pass one with a fake transport.
        method: The HTTP method, such as "GET" or "POST".
        url: The URL to call.
        params: Optional query parameters.
        json: Optional body, sent as JSON.
        headers: Optional extra headers, such as an authorization header. They are added to
            the User-Agent and may replace it.
        timeout: Seconds to wait before giving up.

    Returns:
        The decoded JSON.

    Raises:
        HttpError: If the request fails (timeout, network or any other transport problem),
            the status is 400 or higher, or the body is not JSON.
    """
    try:
        response = client.request(
            method,
            url,
            params=params,
            json=json,
            headers={"User-Agent": USER_AGENT} | (headers or {}),
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.TimeoutException as error:
        # TimeoutException is a kind of TransportError, so it has to be caught first.
        raise HttpError("timeout", f"timeout after {timeout:g}s calling {url}") from error
    except httpx.TransportError as error:
        raise HttpError("network", f"{type(error).__name__} calling {url}: {error}") from error
    except httpx.HTTPError as error:
        raise HttpError("other", f"{type(error).__name__} calling {url}: {error}") from error

    host = response.url.host
    if response.status_code >= 400:
        raise HttpError(
            "status", f"HTTP {response.status_code} from {host}", status=response.status_code
        )
    try:
        return response.json()
    except ValueError as error:
        raise HttpError("bad_response", f"response from {host} is not valid JSON") from error
