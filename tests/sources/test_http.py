from collections.abc import Callable

import httpx
import pytest

from job_scout.http import USER_AGENT
from job_scout.sources.errors import FetchError
from job_scout.sources.http import get_json

Handler = Callable[[httpx.Request], httpx.Response]


def client_for(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_returns_the_decoded_json() -> None:
    client = client_for(lambda request: httpx.Response(200, json={"data": [1, 2]}))
    assert get_json(client, "https://x.test/api") == {"data": [1, 2]}


def test_sends_a_user_agent_and_the_query_parameters() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    get_json(client_for(handler), "https://x.test/api", params={"page": 2})

    assert seen[0].headers["user-agent"] == USER_AGENT
    assert seen[0].url.params["page"] == "2"


def test_follows_a_redirect() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://x.test/new"})
        return httpx.Response(200, json={"ok": True})

    assert get_json(client_for(handler), "https://x.test/old") == {"ok": True}


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (403, "blocked"),
        (429, "blocked"),
        (404, "http_error"),
        (500, "http_error"),
        (503, "http_error"),
    ],
)
def test_an_error_status_is_typed_and_names_the_status(status: int, error_type: str) -> None:
    client = client_for(lambda request: httpx.Response(status))

    with pytest.raises(FetchError) as caught:
        get_json(client, "https://x.test/api")

    assert caught.value.error_type == error_type
    assert f"HTTP {status} from x.test" == caught.value.reason


def test_a_timeout_is_typed_and_names_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(FetchError) as caught:
        get_json(client_for(handler), "https://x.test/api")

    assert caught.value.error_type == "timeout"
    assert "20s" in caught.value.reason
    assert "https://x.test/api" in caught.value.reason


def test_a_connection_failure_is_a_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("name resolution failed", request=request)

    with pytest.raises(FetchError) as caught:
        get_json(client_for(handler), "https://x.test/api")

    assert caught.value.error_type == "network"
    assert "ConnectError" in caught.value.reason


def test_a_body_that_is_not_json_is_a_bad_response() -> None:
    client = client_for(lambda request: httpx.Response(200, text="<html>maintenance</html>"))

    with pytest.raises(FetchError) as caught:
        get_json(client, "https://x.test/api")

    assert caught.value.error_type == "bad_response"
    assert "not valid JSON" in caught.value.reason


def test_any_other_http_error_is_typed_other() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(FetchError) as caught:
        get_json(client_for(handler), "https://x.test/api")

    assert caught.value.error_type == "other"
