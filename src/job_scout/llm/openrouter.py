"""Embeddings from OpenRouter, the free NVIDIA model.

An embedding is a list of numbers that stands for the meaning of a text, so two texts about
the same thing end up close together. The free quota is small (about 50 requests a day), so
`embed` sends many texts in one request.
"""

import logging
import os
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from job_scout.http import HttpError, request_json
from job_scout.llm.errors import LlmError, LlmErrorKind

logger = logging.getLogger(__name__)

EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
EMBEDDING_MODEL = "nvidia/nemotron-3.5-embed-8b:free"
API_KEY_VAR = "FREE_KEY"
# A guess, kept low so a request stays small. Each batch costs one of the daily requests.
BATCH_SIZE = 64
# An 8B model embedding many descriptions takes longer than a plain API call.
EMBED_TIMEOUT_SECONDS = 60.0


class _Embedding(BaseModel):
    index: int
    embedding: list[float]


class _EmbeddingsResponse(BaseModel):
    data: list[_Embedding]


def api_key() -> str:
    """Return the OpenRouter key from the FREE_KEY environment variable.

    Raises:
        LlmError: Of kind `missing_key` if the variable is not set.
    """
    key = os.environ.get(API_KEY_VAR)
    if not key:
        raise LlmError("missing_key", f"{API_KEY_VAR} is not set. See .env.example.")
    return key


def embed(
    client: httpx.Client,
    texts: list[str],
    *,
    model: str = EMBEDDING_MODEL,
    key: str | None = None,
) -> list[list[float]]:
    """Return one embedding per text, in the same order.

    Texts go out in batches of `BATCH_SIZE`. If any batch fails nothing is returned, so the
    caller never works with half an answer.

    Args:
        client: The HTTP client to use. Tests pass one with a fake transport.
        texts: The texts to embed. An empty list makes no request.
        model: The OpenRouter model id.
        key: The API key. Defaults to the FREE_KEY environment variable.

    Returns:
        A list of embeddings, as long as `texts`, all of the same length.

    Raises:
        LlmError: If the key is missing, the call fails (`rate_limited` when the free quota is
            used up) or the answer is not the embeddings we asked for.
    """
    if not texts:
        return []
    token = key or api_key()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        vectors.extend(_embed_batch(client, texts[start : start + BATCH_SIZE], model, token))
    if len({len(vector) for vector in vectors}) != 1:
        raise LlmError("bad_response", "the embeddings do not all have the same length")
    return vectors


def _embed_batch(
    client: httpx.Client, texts: list[str], model: str, token: str
) -> list[list[float]]:
    """Send one request and check that it holds exactly one embedding per text."""
    try:
        payload = request_json(
            client,
            "POST",
            EMBEDDINGS_URL,
            json={"model": model, "input": texts},
            headers={"Authorization": f"Bearer {token}"},
            timeout=EMBED_TIMEOUT_SECONDS,
        )
    except HttpError as error:
        raise LlmError(_kind_of(error), error.reason) from error
    _raise_if_error_body(payload)
    try:
        items = _EmbeddingsResponse.model_validate(payload).data
    except ValidationError as error:
        raise LlmError("bad_response", "the answer has no list of embeddings") from error
    if sorted(item.index for item in items) != list(range(len(texts))):
        raise LlmError(
            "bad_response", f"asked for {len(texts)} embeddings, got {len(items)} or wrong indexes"
        )
    return [item.embedding for item in sorted(items, key=lambda item: item.index)]


def _kind_of(error: HttpError) -> LlmErrorKind:
    """Map a failed call to the kind of model error."""
    if error.kind != "status":
        return error.kind
    return _kind_of_status(error.status)


def _kind_of_status(status: int | None) -> LlmErrorKind:
    if status == 429:
        return "rate_limited"
    if status in (401, 403):
        return "auth"
    return "http_error"


def _raise_if_error_body(payload: Any) -> None:
    """Raise if OpenRouter answered 200 with an error in the body, which it sometimes does."""
    if not isinstance(payload, dict) or "error" not in payload:
        return
    error = payload["error"]
    code = error.get("code") if isinstance(error, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    status = code if isinstance(code, int) else None
    logger.warning("OpenRouter returned an error in the body: %s", error)
    raise LlmError(_kind_of_status(status), f"OpenRouter error {code}: {message}")
