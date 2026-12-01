from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError

from job_scout.sources.sync import SourceEntry, load_sources, sync_sources

REPO_SOURCES_FILE = Path(__file__).parent.parent.parent / "sources.yaml"


def write_yaml(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(text)
    return path


def entry(name: str = "demo", **overrides: object) -> SourceEntry:
    fields = {"name": name, "kind": "job_board", "method": "api", "base_url": "https://x.test"}
    return SourceEntry(**{**fields, **overrides})


def test_load_sources_reads_valid_file(tmp_path: Path) -> None:
    path = write_yaml(
        tmp_path,
        "sources:\n  - {name: demo, kind: job_board, method: api, base_url: 'https://x.test'}\n",
    )
    [source] = load_sources(path)
    assert source.name == "demo"
    assert source.fetch_every == "6 hours"
    assert source.active is True


def test_load_sources_rejects_unknown_method(tmp_path: Path) -> None:
    path = write_yaml(
        tmp_path,
        "sources:\n  - {name: demo, kind: job_board, method: carrier_pigeon, base_url: x}\n",
    )
    with pytest.raises(ValidationError):
        load_sources(path)


def test_load_sources_rejects_duplicate_names(tmp_path: Path) -> None:
    path = write_yaml(
        tmp_path,
        "sources:\n"
        "  - {name: demo, kind: job_board, method: api, base_url: x}\n"
        "  - {name: demo, kind: news, method: rss, base_url: y}\n",
    )
    with pytest.raises(ValidationError, match="duplicate source names: demo"):
        load_sources(path)


def test_repo_sources_file_is_valid() -> None:
    assert load_sources(REPO_SOURCES_FILE)


def test_sync_inserts_sources(db: psycopg.Connection) -> None:
    assert sync_sources(db, [entry("demo_a"), entry("demo_b", kind="news", method="rss")]) == 2
    rows = db.execute(
        "SELECT name, kind, method FROM sources WHERE name LIKE %s ORDER BY name", ("demo_%",)
    ).fetchall()
    assert rows == [("demo_a", "job_board", "api"), ("demo_b", "news", "rss")]


def test_sync_twice_does_not_duplicate_and_updates(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo", base_url="https://old.test")])
    sync_sources(db, [entry("demo", base_url="https://new.test")])
    rows = db.execute("SELECT base_url FROM sources WHERE name = %s", ("demo",)).fetchall()
    assert rows == [("https://new.test",)]


def test_sync_keeps_a_source_switched_off_in_the_database(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo")])
    db.execute("UPDATE sources SET active = false WHERE name = %s", ("demo",))
    sync_sources(db, [entry("demo")])
    row = db.execute("SELECT active FROM sources WHERE name = %s", ("demo",)).fetchone()
    assert row == (False,)
