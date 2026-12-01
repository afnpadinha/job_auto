"""Load sources.yaml and sync it into the `sources` table."""

from pathlib import Path
from typing import Literal

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict, model_validator

# These literals mirror the enums in db/schema.sql; the database rejects anything else too.
SourceKind = Literal["job_board", "news", "careers_page", "manual"]
FetchMethod = Literal["api", "rss", "scrape", "email", "ats", "paste"]


class SourceEntry(BaseModel):
    """One source as written in sources.yaml."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: SourceKind
    method: FetchMethod
    base_url: str
    fetch_every: str = "6 hours"
    active: bool = True


class SourcesFile(BaseModel):
    """The whole sources.yaml: a list of sources with unique names."""

    model_config = ConfigDict(extra="forbid")

    sources: list[SourceEntry]

    @model_validator(mode="after")
    def names_are_unique(self) -> "SourcesFile":
        """Reject two entries with the same name."""
        names = [entry.name for entry in self.sources]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"duplicate source names: {', '.join(duplicates)}")
        return self


def load_sources(path: Path) -> list[SourceEntry]:
    """Read and validate a sources.yaml file.

    Args:
        path: Location of the YAML file.

    Returns:
        The validated source entries, in file order.

    Raises:
        pydantic.ValidationError: If the file does not match the expected shape.
    """
    raw = yaml.safe_load(path.read_text())
    return SourcesFile.model_validate(raw).sources


def sync_sources(conn: psycopg.Connection, entries: list[SourceEntry]) -> int:
    """Insert new sources and update existing ones, matched by name.

    Never deletes: a source removed from the file stays in the database. The
    `active` flag is only set on insert, so a source switched off in the
    database is not switched back on by the next sync. The caller commits.

    Args:
        conn: An open connection.
        entries: The sources to sync.

    Returns:
        The number of entries synced.
    """
    for entry in entries:
        conn.execute(
            """
            INSERT INTO sources (name, kind, method, base_url, fetch_every, active)
            VALUES (%(name)s, %(kind)s, %(method)s, %(base_url)s,
                    %(fetch_every)s::interval, %(active)s)
            ON CONFLICT (name) DO UPDATE
               SET kind = EXCLUDED.kind,
                   method = EXCLUDED.method,
                   base_url = EXCLUDED.base_url,
                   fetch_every = EXCLUDED.fetch_every
            """,
            entry.model_dump(),
        )
    return len(entries)
