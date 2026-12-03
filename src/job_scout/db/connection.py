"""Open connections to the Job Scout Postgres database."""

import os

import psycopg

DATABASE_URL_VAR = "DATABASE_URL"


def database_url() -> str:
    """Return the database URL from the DATABASE_URL environment variable.

    Raises:
        RuntimeError: If DATABASE_URL is not set.
    """
    url = os.environ.get(DATABASE_URL_VAR)
    if not url:
        raise RuntimeError(f"{DATABASE_URL_VAR} is not set. See .env.example for the format.")
    return url


def connect(url: str | None = None) -> psycopg.Connection:
    """Open a connection to Postgres.

    Args:
        url: Connection URL. Defaults to DATABASE_URL from the environment.

    Returns:
        A new connection. The caller owns it and must close it. Changes are
        only saved when the caller commits.
    """
    return psycopg.connect(url or database_url())
