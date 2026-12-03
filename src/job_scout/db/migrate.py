"""Apply the numbered SQL files in `db/migrations` to the database, once each, in order.

A file is named `<4 digits>_<name>.sql`, for example `0001_add_partial_status.sql`. The
versions start at 0000 and have no gaps. A table, `schema_migrations`, remembers which
files already ran, so running this again does nothing. `db/schema.sql` stays the readable
design; a test keeps it equal to what the migrations build.

Run it by hand with `python -m job_scout.db.migrate`. The worker runs it on start.
"""

import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

from job_scout.db.connection import database_url

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

_FILE_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
_LOCK_KEY = "job-scout-migrate"


class MigrationError(Exception):
    """The migrations cannot be applied. Nothing was changed by the file that failed."""


class LegacyDatabaseError(MigrationError):
    """The database has tables but no record of how they got there, so it is left alone."""


@dataclass(frozen=True)
class Migration:
    """One migration file."""

    version: str
    name: str
    path: Path


def list_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Read the migration files in version order.

    Raises:
        MigrationError: If the folder is missing or empty, a file name is wrong, two files
            share a version, or the versions do not run 0000, 0001, 0002 without gaps.
    """
    if not directory.is_dir():
        raise MigrationError(f"Migrations folder not found: {directory}")
    found: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = _FILE_NAME.match(path.name)
        if match is None:
            raise MigrationError(f"Bad migration file name: {path.name} (want 0001_some_name.sql)")
        found.append(Migration(version=match[1], name=match[2], path=path))
    if not found:
        raise MigrationError(f"No migration files in {directory}")
    versions = [migration.version for migration in found]
    if versions != [f"{number:04d}" for number in range(len(found))]:
        raise MigrationError(f"Migration versions must be 0000, 0001, ... with no gaps: {versions}")
    return found


def migrate(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Bring the database up to date.

    One lock is held for the whole run, so two workers starting at once cannot both apply
    the same file. Each file runs in its own transaction together with its ledger row: if it
    fails, that file leaves no trace, the files before it stay applied, and the next run
    tries it again.

    Args:
        url: The database to migrate.
        directory: The folder with the migration files.

    Returns:
        The versions applied by this call (empty if the database was already up to date).

    Raises:
        LegacyDatabaseError: If the database has tables but no `schema_migrations` table.
        MigrationError: If the files are not valid, the database is ahead of the files, or a
            file fails.
    """
    migrations = list_migrations(directory)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (_LOCK_KEY,))
        try:
            return _apply_missing(conn, migrations)
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (_LOCK_KEY,))


def _apply_missing(conn: psycopg.Connection, migrations: list[Migration]) -> list[str]:
    _prepare_ledger(conn)
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    ahead = applied - {migration.version for migration in migrations}
    if ahead:
        raise MigrationError(
            f"The database has migrations this code does not know: {sorted(ahead)}. "
            "It was migrated by a newer version of the code."
        )
    done: list[str] = []
    for migration in migrations:
        if migration.version in applied:
            continue
        try:
            with conn.transaction():
                conn.execute(migration.path.read_text())
                conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                    (migration.version, migration.name),
                )
        except psycopg.Error as error:
            raise MigrationError(f"Migration {migration.path.name} failed: {error}") from error
        logger.info("Applied migration %s_%s", migration.version, migration.name)
        done.append(migration.version)
    return done


def _prepare_ledger(conn: psycopg.Connection) -> None:
    """Create `schema_migrations`, unless the database is one we do not know how to trust."""
    has_ledger = conn.execute("SELECT to_regclass('public.schema_migrations')").fetchone()
    if has_ledger is not None and has_ledger[0] is not None:
        return
    tables = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()
    if tables is not None and tables[0] > 0:
        raise LegacyDatabaseError(
            "The database has tables but no schema_migrations table, so it is not known "
            "which schema it has. Nothing was changed. If it holds nothing you need, wipe "
            "it with `docker compose down -v` and start again."
        )
    conn.execute(
        """
        CREATE TABLE schema_migrations (
          version    text PRIMARY KEY,
          name       text NOT NULL,
          applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def main() -> None:
    """Migrate the database in DATABASE_URL and say what was done."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        applied = migrate(database_url())
    except MigrationError as error:
        logger.error("%s", error)
        sys.exit(1)
    logger.info("Applied %d migration(s)", len(applied))


if __name__ == "__main__":
    main()
