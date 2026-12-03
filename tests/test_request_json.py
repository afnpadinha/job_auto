"""The shared HTTP call: what it sends, and how every failure is described."""

import json
from collections.abc import Callable

import httpx
import pytest

from job_scout.http import TIMEOUT_SECONDS, USER_AGENT, HttpError, request_json

Handler = Callable[[httpx.Request], httpx.Response]


def client_for(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_returns_the_decoded_json() -> None:
    client = client_for(lambda request: httpx.Response(200, json={"data": [1, 2]}))
    assert request_json(client, "GET", "https://x.test/api") == {"data": [1, 2]}


def test_sends_the_method_the_body_and_the_query_parameters() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    request_json(
        client_for(handler), "POST", "https://x.test/api", params={"page": 2}, json={"a": [1]}
    )

    assert seen[0].method == "POST"
    assert seen[0].url.params["page"] == "2"
    assert json.loads(seen[0].content) == {"a": [1]}


def test_sends_a_user_agent_and_keeps_extra_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    request_json(
        client_for(handler), "GET", "https://x.test/api", headers={"Authorization": "Bearer k"}
    )

    assert seen[0].headers["user-agent"] == USER_AGENT
    assert seen[0].headers["authorization"] == "Bearer k"


def test_an_extra_header_can_replace_the_user_agent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    request_json(client_for(handler), "GET", "https://x.test", headers={"User-Agent": "mine"})

    assert seen[0].headers["user-agent"] == "mine"


def test_follows_a_redirect() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://x.test/new"})
        return httpx.Response(200, json={"ok": True})

    assert request_json(client_for(handler), "GET", "https://x.test/old") == {"ok": True}


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_an_error_status_is_kind_status_and_keeps_the_code(status: int) -> None:
    client = client_for(lambda request: httpx.Response(status))

    with pytest.raises(HttpError) as caught:
        request_json(client, "GET", "https://x.test/api")

    assert caught.value.kind == "status"
    assert caught.value.status == status
    assert caught.value.reason == f"HTTP {status} from x.test"


def test_a_status_below_400_is_not_an_error() -> None:
    client = client_for(lambda request: httpx.Response(201, json={"created": True}))
    assert request_json(client, "POST", "https://x.test/api") == {"created": True}


def test_a_timeout_names_the_wait_and_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(HttpError) as caught:
        request_json(client_for(handler), "GET", "https://x.test/api")

    assert caught.value.kind == "timeout"
    assert caught.value.status is None
    assert f"{TIMEOUT_SECONDS:g}s" in caught.value.reason
    assert "https://x.test/api" in caught.value.reason


def test_the_timeout_can_be_changed_and_is_passed_to_the_client() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(HttpError) as caught:
        request_json(client_for(handler), "GET", "https://x.test/api", timeout=60.0)

    assert "60s" in caught.value.reason
    assert seen[0]["read"] == 60.0


def test_a_connection_failure_is_a_network_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("name resolution failed", request=request)

    with pytest.raises(HttpError) as caught:
        request_json(client_for(handler), "GET", "https://x.test/api")

    assert caught.value.kind == "network"
    assert "ConnectError" in caught.value.reason


def test_a_body_that_is_not_json_is_a_bad_response() -> None:
    client = client_for(lambda request: httpx.Response(200, text="<html>maintenance</html>"))

    with pytest.raises(HttpError) as caught:
        request_json(client, "GET", "https://x.test/api")

    assert caught.value.kind == "bad_response"
    assert "not valid JSON" in caught.value.reason


def test_any_other_http_error_is_kind_other() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop", request=request)

    with pytest.raises(HttpError) as caught:
        request_json(client_for(handler), "GET", "https://x.test/api")

    assert caught.value.kind == "other"
