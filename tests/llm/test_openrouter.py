"""The embeddings client with a fake OpenRouter: no network, no real key."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from job_scout.llm import openrouter
from job_scout.llm.errors import LlmError
from job_scout.llm.openrouter import (
    API_KEY_VAR,
    BATCH_SIZE,
    EMBEDDING_MODEL,
    EMBEDDINGS_URL,
    api_key,
    embed,
)

Handler = Callable[[httpx.Request], httpx.Response]
KEY = "test-key-123"


def client_for(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def embeddings_for(request: httpx.Request, *, shuffle: bool = False) -> httpx.Response:
    """Answer like OpenRouter: the vector of a text "7" is [7.0, 1.0]."""
    texts = json.loads(request.content)["input"]
    data = [{"index": i, "embedding": [float(text), 1.0]} for i, text in enumerate(texts)]
    return httpx.Response(200, json={"data": data[::-1] if shuffle else data})


def fail_with(status: int) -> httpx.Client:
    return client_for(lambda request: httpx.Response(status))


def kind_of_failure(client: httpx.Client, texts: list[str] | None = None) -> str:
    with pytest.raises(LlmError) as caught:
        embed(client, texts or ["1"], key=KEY)
    return caught.value.kind


# ---- what is sent ----------------------------------------------------------------------------


def test_embed_posts_the_model_the_texts_and_the_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return embeddings_for(request)

    embed(client_for(handler), ["1", "2"], key=KEY)

    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == EMBEDDINGS_URL
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(seen[0].content) == {"model": EMBEDDING_MODEL, "input": ["1", "2"]}


def test_embed_can_use_another_model() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return embeddings_for(request)

    embed(client_for(handler), ["1"], model="other/model", key=KEY)

    assert json.loads(seen[0].content)["model"] == "other/model"


def test_no_texts_means_no_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    assert embed(client_for(handler), [], key=KEY) == []


# ---- what comes back -------------------------------------------------------------------------


def test_embed_returns_one_vector_per_text_in_order() -> None:
    result = embed(client_for(embeddings_for), ["3", "1", "2"], key=KEY)
    assert result == [[3.0, 1.0], [1.0, 1.0], [2.0, 1.0]]


def test_embed_puts_vectors_back_in_order_when_the_answer_is_shuffled() -> None:
    result = embed(
        client_for(lambda request: embeddings_for(request, shuffle=True)), ["3", "1", "2"], key=KEY
    )
    assert result == [[3.0, 1.0], [1.0, 1.0], [2.0, 1.0]]


def test_many_texts_are_sent_in_batches_and_stay_in_order() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(len(json.loads(request.content)["input"]))
        return embeddings_for(request)

    texts = [str(number) for number in range(BATCH_SIZE * 2 + 22)]
    result = embed(client_for(handler), texts, key=KEY)

    assert sizes == [BATCH_SIZE, BATCH_SIZE, 22]
    assert [vector[0] for vector in result] == [float(number) for number in range(len(texts))]


def test_a_failing_batch_fails_the_whole_call() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return embeddings_for(request) if calls == 1 else httpx.Response(429)

    texts = [str(number) for number in range(BATCH_SIZE + 1)]
    with pytest.raises(LlmError) as caught:
        embed(client_for(handler), texts, key=KEY)

    assert caught.value.kind == "rate_limited"
    assert calls == 2


# ---- failures --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (429, "rate_limited"),
        (401, "auth"),
        (403, "auth"),
        (402, "http_error"),
        (404, "http_error"),
        (500, "http_error"),
        (503, "http_error"),
    ],
)
def test_an_error_status_becomes_the_matching_kind(status: int, kind: str) -> None:
    assert kind_of_failure(fail_with(status)) == kind


def test_a_timeout_and_a_network_failure_keep_their_kinds() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    assert kind_of_failure(client_for(timeout)) == "timeout"
    assert kind_of_failure(client_for(network)) == "network"


def test_an_error_inside_a_200_answer_is_handled_like_its_status() -> None:
    def body(code: object) -> httpx.Client:
        payload = {"error": {"code": code, "message": "No allowed providers"}}
        return client_for(lambda request: httpx.Response(200, json=payload))

    assert kind_of_failure(body(429)) == "rate_limited"
    assert kind_of_failure(body(401)) == "auth"
    assert kind_of_failure(body(502)) == "http_error"
    assert kind_of_failure(body(None)) == "http_error"
    assert kind_of_failure(client_for(lambda r: httpx.Response(200, json={"error": "boom"}))) == (
        "http_error"
    )


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "text",
        {},
        {"data": "no"},
        {"data": [{"index": 0}]},
        {"data": [{"index": 0, "embedding": ["a", "b"]}]},
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}]},
        {"data": [{"index": 1, "embedding": [1.0]}]},
        {"data": []},
    ],
    ids=[
        "list",
        "text",
        "no data",
        "data not a list",
        "no vector",
        "vector not numbers",
        "same index twice",
        "wrong index",
        "none returned",
    ],
)
def test_an_answer_that_is_not_the_embeddings_we_asked_for_is_a_bad_response(
    payload: Any,
) -> None:
    client = client_for(lambda request: httpx.Response(200, json=payload))
    assert kind_of_failure(client) == "bad_response"


def test_too_few_embeddings_is_a_bad_response() -> None:
    payload = {"data": [{"index": 0, "embedding": [1.0, 2.0]}]}
    client = client_for(lambda request: httpx.Response(200, json=payload))
    assert kind_of_failure(client, ["1", "2"]) == "bad_response"


def test_a_body_that_is_not_json_is_a_bad_response() -> None:
    client = client_for(lambda request: httpx.Response(200, text="<html>"))
    assert kind_of_failure(client) == "bad_response"


def test_vectors_of_different_lengths_are_a_bad_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": [1.0] * (i + 1)} for i in range(len(texts))]
        return httpx.Response(200, json={"data": data})

    assert kind_of_failure(client_for(handler), ["1", "2"]) == "bad_response"


def test_the_key_never_appears_in_an_error() -> None:
    for client in (fail_with(401), fail_with(500), client_for(lambda r: httpx.Response(200))):
        with pytest.raises(LlmError) as caught:
            embed(client, ["1"], key=KEY)
        assert KEY not in caught.value.reason


# ---- the key ---------------------------------------------------------------------------------


def test_the_key_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_VAR, KEY)
    assert api_key() == KEY


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_key_is_reported_without_a_request(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(API_KEY_VAR, raising=False)
    else:
        monkeypatch.setenv(API_KEY_VAR, value)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with pytest.raises(LlmError) as caught:
        embed(client_for(handler), ["1"])

    assert caught.value.kind == "missing_key"
    assert API_KEY_VAR in caught.value.reason


def test_embed_uses_the_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_KEY_VAR, KEY)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return embeddings_for(request)

    embed(client_for(handler), ["1"])

    assert seen[0].headers["authorization"] == f"Bearer {KEY}"


def test_the_module_names_the_models_we_chose() -> None:
    assert openrouter.EMBEDDING_MODEL == "nvidia/nemotron-3.5-embed-8b:free"
    assert openrouter.API_KEY_VAR == "FREE_KEY"
