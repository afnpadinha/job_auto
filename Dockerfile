# Two images from one file. `app` holds the locked dependencies and the code. `worker` (the last
# stage, so the default) runs `python -m job_scout`. `test` adds pytest and ruff for
# `docker compose run --rm test`.
FROM python:3.12-slim AS app

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: this layer is rebuilt only when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev


# The test image. The tests, the schema and the few repo files the tests read are mounted by
# docker-compose.yml at run time, not copied, so editing a test needs no rebuild.
FROM app AS test
RUN uv sync --frozen


# Keep this stage last: a plain `docker build` or `docker compose build worker` builds the last one.
FROM app AS worker
RUN useradd --system --no-create-home worker
USER worker

# Exec form, so Python is process 1 and receives SIGTERM from `docker stop` itself.
CMD ["/app/.venv/bin/python", "-m", "job_scout"]
