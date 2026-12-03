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


def active_of(db: psycopg.Connection, name: str) -> bool | None:
    row = db.execute("SELECT active FROM sources WHERE name = %s", (name,)).fetchone()
    return None if row is None else row[0]


def test_load_sources_rejects_an_empty_file(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_sources(write_yaml(tmp_path, "sources: []\n"))


def test_sync_switches_off_a_source_that_left_the_file_and_keeps_its_row(
    db: psycopg.Connection,
) -> None:
    sync_sources(db, [entry("demo_a"), entry("demo_b")])

    sync_sources(db, [entry("demo_a")])

    assert active_of(db, "demo_a") is True
    assert active_of(db, "demo_b") is False  # switched off, not deleted


def test_sync_switches_a_source_back_on_when_it_returns_to_the_file(
    db: psycopg.Connection,
) -> None:
    sync_sources(db, [entry("demo_a"), entry("demo_b")])
    sync_sources(db, [entry("demo_a")])

    sync_sources(db, [entry("demo_a"), entry("demo_b")])

    assert active_of(db, "demo_b") is True


def test_the_file_wins_over_a_source_switched_off_by_hand(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo")])
    db.execute("UPDATE sources SET active = false WHERE name = %s", ("demo",))

    sync_sources(db, [entry("demo")])

    assert active_of(db, "demo") is True


def test_sync_follows_active_false_in_the_file(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo")])

    sync_sources(db, [entry("demo", active=False)])

    assert active_of(db, "demo") is False


def test_sync_never_touches_careers_page_sources(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo")])
    db.execute(
        "INSERT INTO sources (name, kind, method, base_url) "
        "VALUES ('acme_careers', 'careers_page', 'ats', 'https://boards.example/acme')"
    )

    sync_sources(db, [entry("demo")])

    assert active_of(db, "acme_careers") is True


def test_sync_leaves_a_source_that_is_already_off_alone(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo_a"), entry("demo_b")])
    sync_sources(db, [entry("demo_a")])

    sync_sources(db, [entry("demo_a")])

    assert active_of(db, "demo_b") is False


def test_a_source_switched_off_by_the_sync_is_no_longer_due(db: psycopg.Connection) -> None:
    sync_sources(db, [entry("demo_a"), entry("demo_b")])
    sync_sources(db, [entry("demo_a")])

    due = [row[0] for row in db.execute("SELECT name FROM source_health WHERE is_due")]

    assert "demo_a" in due
    assert "demo_b" not in due
