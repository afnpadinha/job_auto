"""Load sources.yaml and sync it into the `sources` table.

The file is the boss of the sources it can list: what it says is what the table gets, and a
source dropped from it is switched off. Careers-page sources are created by the app, not
listed in the file, so the sync never touches them.
"""

import logging
from pathlib import Path
from typing import Literal

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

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

    # An empty file is almost surely a mistake, and it would switch every source off.
    sources: list[SourceEntry] = Field(min_length=1)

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
    """Make the `sources` table match the file, matched by name.

    New entries are inserted and existing ones updated, including `active`. A source that is
    not in the file is switched off, never deleted, so its runs and jobs stay. Sources of
    kind `careers_page` are managed by the app and left alone. Safe to run often and from
    several workers at once, even with different file contents: one sync runs at a time. The
    caller commits, which is when the next sync is let in.

    Args:
        conn: An open connection.
        entries: The sources to sync. Must not be empty.

    Returns:
        The number of entries synced.
    """
    # One sync at a time. Each sync locks rows as it goes (the upserts in the file's order,
    # then the switch-off), so two syncs with different files lock them in different orders
    # and deadlock. Taking turns avoids reasoning about lock order at all.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("sync-sources",))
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
                   fetch_every = EXCLUDED.fetch_every,
                   active = EXCLUDED.active
            """,
            entry.model_dump(),
        )
    switched_off = conn.execute(
        """
        UPDATE sources SET active = false
        WHERE active AND kind <> 'careers_page' AND name <> ALL(%s)
        RETURNING name
        """,
        ([entry.name for entry in entries],),
    ).fetchall()
    for (name,) in switched_off:
        logger.warning("Source %s is not in sources.yaml any more, switched it off", name)
    return len(entries)
