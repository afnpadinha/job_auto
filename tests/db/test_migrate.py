"""The migration runner, with small fake migrations in a temp folder.

Each test gets its own scratch database (created and dropped here), so a test can leave tables
behind without touching another. Creating a database needs the CREATEDB privilege, which the
Docker user has. The real migration files are tested elsewhere.
"""

import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from job_scout.db import migrate as migrate_module
from job_scout.db.migrate import (
    LegacyDatabaseError,
    MigrationError,
    list_migrations,
    migrate,
)


@pytest.fixture
def scratch_url(test_db_url: str) -> Iterator[str]:
    """A new, empty database, dropped after the test. Yields its URL."""
    name = f"migrate_{uuid4().hex[:10]}_test"
    with psycopg.connect(test_db_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(test_db_url, dbname=name)
    finally:
        with psycopg.connect(test_db_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def write_files(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text)
    return folder


THREE = {
    "0000_first.sql": "CREATE TABLE first (id int);",
    "0001_second.sql": "CREATE TABLE second (id int); INSERT INTO second VALUES (1);",
    "0002_third.sql": "ALTER TABLE first ADD COLUMN note text;",
}


def ledger(url: str) -> list[tuple[str, str]]:
    with psycopg.connect(url) as conn:
        return conn.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version"
        ).fetchall()


def tables(url: str) -> set[str]:
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {row[0] for row in rows}


# --- reading the folder (no database needed) ---------------------------------------------


def test_list_migrations_reads_the_files_in_version_order(tmp_path: Path) -> None:
    folder = write_files(tmp_path / "m", {"0001_b.sql": "", "0000_a.sql": "", "0002_c.sql": ""})

    found = list_migrations(folder)

    assert [(m.version, m.name) for m in found] == [("0000", "a"), ("0001", "b"), ("0002", "c")]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({}, "No migration files"),
        ({"init.sql": ""}, "Bad migration file name"),
        ({"1_short.sql": ""}, "Bad migration file name"),
        ({"0000_Upper.sql": ""}, "Bad migration file name"),
        ({"0000_a.sql": "", "0000_b.sql": ""}, "no gaps"),
        ({"0000_a.sql": "", "0002_c.sql": ""}, "no gaps"),
        ({"0001_a.sql": ""}, "no gaps"),
    ],
    ids=["empty", "no number", "short number", "uppercase", "duplicate", "gap", "starts at 1"],
)
def test_list_migrations_refuses_a_folder_that_is_not_in_order(
    tmp_path: Path, files: dict[str, str], message: str
) -> None:
    with pytest.raises(MigrationError, match=message):
        list_migrations(write_files(tmp_path / "m", files))


def test_list_migrations_refuses_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="not found"):
        list_migrations(tmp_path / "nope")


# --- applying them -----------------------------------------------------------------------


def test_migrate_applies_every_file_in_order_and_writes_the_ledger(
    tmp_path: Path, scratch_url: str
) -> None:
    folder = write_files(tmp_path / "m", THREE)

    assert migrate(scratch_url, folder) == ["0000", "0001", "0002"]

    assert ledger(scratch_url) == [("0000", "first"), ("0001", "second"), ("0002", "third")]
    assert tables(scratch_url) == {"first", "second", "schema_migrations"}


def test_migrate_twice_does_nothing_the_second_time(tmp_path: Path, scratch_url: str) -> None:
    folder = write_files(tmp_path / "m", THREE)
    migrate(scratch_url, folder)

    assert migrate(scratch_url, folder) == []

    assert len(ledger(scratch_url)) == 3


def test_migrate_applies_only_the_files_added_since_the_last_run(
    tmp_path: Path, scratch_url: str
) -> None:
    folder = write_files(tmp_path / "m", {k: v for k, v in THREE.items() if k < "0002"})
    migrate(scratch_url, folder)
    write_files(folder, {"0002_third.sql": THREE["0002_third.sql"]})

    assert migrate(scratch_url, folder) == ["0002"]


def test_a_failing_file_leaves_no_trace_keeps_the_earlier_ones_and_is_retried(
    tmp_path: Path, scratch_url: str
) -> None:
    folder = write_files(
        tmp_path / "m",
        {
            "0000_ok.sql": "CREATE TABLE ok (id int);",
            "0001_broken.sql": "CREATE TABLE half (id int); SELECT 1/0;",
            "0002_after.sql": "CREATE TABLE after (id int);",
        },
    )

    with pytest.raises(MigrationError, match="0001_broken.sql failed"):
        migrate(scratch_url, folder)

    assert ledger(scratch_url) == [("0000", "ok")]
    assert tables(scratch_url) == {"ok", "schema_migrations"}  # no half table, no 0002

    write_files(folder, {"0001_broken.sql": "CREATE TABLE fixed (id int);"})
    assert migrate(scratch_url, folder) == ["0001", "0002"]
    assert tables(scratch_url) == {"ok", "fixed", "after", "schema_migrations"}


def test_a_file_that_adds_an_enum_value_and_uses_it_fails_but_two_files_work(
    tmp_path: Path, scratch_url: str
) -> None:
    """The reason `partial` will need two migrations: Postgres 16 forbids using the new value
    in the transaction that adds it."""
    base = {"0000_type.sql": "CREATE TYPE mood AS ENUM ('a');"}
    one_file = write_files(
        tmp_path / "one",
        base | {"0001_both.sql": "ALTER TYPE mood ADD VALUE 'b'; SELECT 'b'::mood;"},
    )
    with pytest.raises(MigrationError, match="0001_both.sql failed"):
        migrate(scratch_url, one_file)

    two_files = write_files(
        tmp_path / "two",
        base
        | {
            "0001_add.sql": "ALTER TYPE mood ADD VALUE 'b';",
            "0002_use.sql": "CREATE TABLE feelings (m mood CHECK (m = 'b'::mood));",
        },
    )
    assert migrate(scratch_url, two_files) == ["0001", "0002"]


def test_a_file_whose_ledger_row_cannot_be_written_is_undone_with_it(
    tmp_path: Path, scratch_url: str
) -> None:
    """A crash between running a file and recording it must not leave the file applied."""
    folder = write_files(
        tmp_path / "m",
        {
            "0000_ok.sql": "CREATE TABLE ok (id int);",
            # Makes the ledger insert for 0001 fail, after the file's own statements ran.
            "0001_trap.sql": "CREATE TABLE sneaky (id int); "
            "ALTER TABLE schema_migrations ADD CONSTRAINT trap CHECK (version <> '0001');",
        },
    )

    with pytest.raises(MigrationError, match="0001_trap.sql failed"):
        migrate(scratch_url, folder)

    assert tables(scratch_url) == {"ok", "schema_migrations"}  # `sneaky` was undone
    assert ledger(scratch_url) == [("0000", "ok")]


# --- databases it must not touch ---------------------------------------------------------


def test_a_database_with_tables_but_no_ledger_is_refused_and_left_alone(
    tmp_path: Path, scratch_url: str
) -> None:
    with psycopg.connect(scratch_url, autocommit=True) as conn:
        conn.execute("CREATE TABLE precious (id int)")
        conn.execute("INSERT INTO precious VALUES (42)")

    with pytest.raises(LegacyDatabaseError, match="docker compose down -v"):
        migrate(scratch_url, write_files(tmp_path / "m", THREE))

    assert tables(scratch_url) == {"precious"}  # no ledger created, no migration applied
    with psycopg.connect(scratch_url) as conn:
        assert conn.execute("SELECT id FROM precious").fetchall() == [(42,)]


def test_a_database_migrated_by_newer_code_is_refused_and_left_alone(
    tmp_path: Path, scratch_url: str
) -> None:
    newer = write_files(tmp_path / "newer", THREE)
    migrate(scratch_url, newer)
    older = write_files(tmp_path / "older", {k: v for k, v in THREE.items() if k < "0002"})

    with pytest.raises(MigrationError, match="newer version"):
        migrate(scratch_url, older)

    assert len(ledger(scratch_url)) == 3


# --- two workers at once -----------------------------------------------------------------


def test_two_workers_starting_together_apply_each_file_exactly_once(
    tmp_path: Path, scratch_url: str
) -> None:
    """The files create their tables without IF NOT EXISTS, so applying one twice would fail."""
    folder = write_files(
        tmp_path / "m", {f"{n:04d}_t{n}.sql": f"CREATE TABLE t{n} (id int);" for n in range(6)}
    )
    barrier = Barrier(3)

    def start() -> list[str]:
        barrier.wait(timeout=10)
        return migrate(scratch_url, folder)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [future.result() for future in [pool.submit(start) for _ in range(3)]]

    applied = [version for result in results for version in result]
    assert sorted(applied) == [f"{n:04d}" for n in range(6)]  # each exactly once, in total
    assert len(ledger(scratch_url)) == 6


# --- the command -------------------------------------------------------------------------


def test_the_command_exits_with_an_error_when_migrating_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(url: str) -> list[str]:
        raise MigrationError("something is wrong")

    monkeypatch.setenv("DATABASE_URL", "postgresql://x@127.0.0.1:1/none")
    monkeypatch.setattr(migrate_module, "migrate", fail)

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        migrate_module.main()

    assert stop.value.code == 1
    assert "something is wrong" in caplog.text
