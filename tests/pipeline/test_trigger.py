from datetime import timedelta

import psycopg
import pytest

from job_scout.pipeline.trigger import (
    close_abandoned_runs,
    due_sources,
    finish_run,
    lock_open_run,
    start_run,
)


def add_source(db: psycopg.Connection, name: str, method: str = "api", active: bool = True) -> int:
    row = db.execute(
        "INSERT INTO sources (name, kind, method, base_url, active) "
        "VALUES (%s, 'job_board', %s, 'https://x.test', %s) RETURNING id",
        (name, method, active),
    ).fetchone()
    assert row is not None
    return row[0]


def test_due_sources_returns_only_the_due_ones(db: psycopg.Connection) -> None:
    due_id = add_source(db, "due")
    add_source(db, "inactive", active=False)
    add_source(db, "pasted", method="paste")
    recent_id = add_source(db, "recent")
    start_run(db, recent_id)

    assert [(s.source_id, s.name, s.method) for s in due_sources(db)] == [(due_id, "due", "api")]


def test_due_sources_carry_the_base_url_stored_in_the_database(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    db.execute(
        "UPDATE sources SET base_url = 'https://elsewhere.test/api' WHERE id = %s", (source_id,)
    )

    [due] = due_sources(db)

    assert (due.source_id, due.base_url) == (source_id, "https://elsewhere.test/api")


def test_due_sources_lists_never_fetched_before_the_longest_waiting(
    db: psycopg.Connection,
) -> None:
    old_id = add_source(db, "old")
    db.execute(
        "INSERT INTO source_runs (source_id, started_at) VALUES (%s, now() - interval '7 hours')",
        (old_id,),
    )
    new_id = add_source(db, "never")

    assert [s.source_id for s in due_sources(db)] == [new_id, old_id]


def test_start_run_opens_a_run_and_the_source_is_no_longer_due(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")

    run_id = start_run(db, source_id)

    row = db.execute(
        "SELECT source_id, started_at IS NOT NULL, finished_at FROM source_runs WHERE id = %s",
        (run_id,),
    ).fetchone()
    assert row == (source_id, True, None)
    assert due_sources(db) == []


def test_start_run_refuses_a_source_that_is_already_running(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")

    first = start_run(db, source_id)
    second = start_run(db, source_id)

    assert first is not None
    assert second is None
    count = db.execute(
        "SELECT count(*) FROM source_runs WHERE source_id = %s", (source_id,)
    ).fetchone()
    assert count == (1,)


def test_start_run_allows_different_sources_at_the_same_time(db: psycopg.Connection) -> None:
    first = start_run(db, add_source(db, "one"))
    second = start_run(db, add_source(db, "two"))

    assert first is not None
    assert second is not None


def test_start_run_works_again_once_the_run_is_finished(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    run_id = start_run(db, source_id)
    assert run_id is not None
    finish_run(db, run_id)

    assert start_run(db, source_id) is not None


def test_finish_run_records_counts_and_counts_as_a_success(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    run_id = start_run(db, source_id)

    finish_run(db, run_id, found=10, new=4, failed=1)

    run = db.execute(
        "SELECT found, new, failed, error, finished_at IS NOT NULL FROM source_runs WHERE id = %s",
        (run_id,),
    ).fetchone()
    assert run == (10, 4, 1, None, True)
    health = db.execute(
        "SELECT last_success_at IS NOT NULL, consecutive_failures FROM source_health "
        "WHERE source_id = %s",
        (source_id,),
    ).fetchone()
    assert health == (True, 0)


def test_finish_run_with_an_error_counts_as_a_failure(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    run_id = start_run(db, source_id)

    finish_run(db, run_id, error="HTTP 500 from demo", error_type="http_error")

    health = db.execute(
        "SELECT last_success_at, consecutive_failures FROM source_health WHERE source_id = %s",
        (source_id,),
    ).fetchone()
    assert health == (None, 1)
    saved = db.execute(
        "SELECT error, error_type FROM source_runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert saved == ("HTTP 500 from demo", "http_error")


@pytest.mark.parametrize(
    ("error", "error_type"),
    [("HTTP 500", None), (None, "http_error")],
    ids=["error without type", "type without error"],
)
def test_finish_run_needs_error_and_type_together(
    db: psycopg.Connection, error: str | None, error_type: str | None
) -> None:
    run_id = start_run(db, add_source(db, "demo"))

    with pytest.raises(psycopg.errors.CheckViolation):
        finish_run(db, run_id, error=error, error_type=error_type)  # type: ignore[arg-type]


def test_finish_run_rejects_an_unknown_run(db: psycopg.Connection) -> None:
    with pytest.raises(ValueError, match="No source run with id"):
        finish_run(db, run_id=-1)


def open_run_started(db: psycopg.Connection, source_id: int, age: timedelta) -> int:
    """Insert a run that was started `age` ago and is still open."""
    row = db.execute(
        "INSERT INTO source_runs (source_id, started_at) VALUES (%s, now() - %s) RETURNING id",
        (source_id, age),
    ).fetchone()
    assert row is not None
    return row[0]


def test_close_abandoned_runs_closes_an_old_open_run_as_failed(db: psycopg.Connection) -> None:
    run_id = open_run_started(db, add_source(db, "demo"), age=timedelta(hours=2))

    assert close_abandoned_runs(db) == 1

    row = db.execute(
        "SELECT finished_at IS NOT NULL, error, error_type FROM source_runs WHERE id = %s",
        (run_id,),
    ).fetchone()
    assert row == (True, "abandoned: run was still open after 12 minutes", "other")


def test_close_abandoned_runs_leaves_a_recent_open_run_alone(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    run_id = start_run(db, source_id)

    assert close_abandoned_runs(db) == 0

    row = db.execute("SELECT finished_at FROM source_runs WHERE id = %s", (run_id,)).fetchone()
    assert row == (None,)


def test_close_abandoned_runs_does_not_touch_a_finished_run(db: psycopg.Connection) -> None:
    run_id = open_run_started(db, add_source(db, "demo"), age=timedelta(hours=5))
    finish_run(db, run_id, found=3, new=1)
    before = db.execute(
        "SELECT finished_at, error, found, new FROM source_runs WHERE id = %s", (run_id,)
    ).fetchone()

    assert close_abandoned_runs(db) == 0

    after = db.execute(
        "SELECT finished_at, error, found, new FROM source_runs WHERE id = %s", (run_id,)
    ).fetchone()
    assert after == before


def test_close_abandoned_runs_uses_the_age_it_is_given(db: psycopg.Connection) -> None:
    open_run_started(db, add_source(db, "demo"), age=timedelta(minutes=5))

    assert close_abandoned_runs(db) == 0  # younger than the default 12 minutes
    assert close_abandoned_runs(db, max_age=timedelta(minutes=2)) == 1


def test_a_source_can_be_started_again_after_its_run_was_abandoned(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    open_run_started(db, source_id, age=timedelta(hours=2))
    assert start_run(db, source_id) is None  # the stale run still blocks it

    close_abandoned_runs(db)

    assert start_run(db, source_id) is not None


def test_an_abandoned_run_counts_as_a_failure_in_source_health(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    open_run_started(db, source_id, age=timedelta(hours=2))

    close_abandoned_runs(db)

    health = db.execute(
        "SELECT last_success_at, consecutive_failures FROM source_health WHERE source_id = %s",
        (source_id,),
    ).fetchone()
    assert health == (None, 1)


def test_lock_open_run_is_true_for_an_open_run(db: psycopg.Connection) -> None:
    run_id = start_run(db, add_source(db, "demo"))
    assert run_id is not None

    assert lock_open_run(db, run_id) is True


def test_lock_open_run_is_false_for_a_finished_run_an_abandoned_run_and_an_unknown_one(
    db: psycopg.Connection,
) -> None:
    finished = start_run(db, add_source(db, "finished"))
    assert finished is not None
    finish_run(db, finished)
    abandoned = open_run_started(db, add_source(db, "abandoned"), age=timedelta(hours=2))
    close_abandoned_runs(db)

    assert lock_open_run(db, finished) is False
    assert lock_open_run(db, abandoned) is False
    assert lock_open_run(db, -1) is False


def test_finish_run_says_it_closed_the_run(db: psycopg.Connection) -> None:
    run_id = start_run(db, add_source(db, "demo"))
    assert run_id is not None

    assert finish_run(db, run_id, found=1) is True


def test_finish_run_leaves_a_run_that_is_already_closed_exactly_as_it_is(
    db: psycopg.Connection,
) -> None:
    run_id = open_run_started(db, add_source(db, "demo"), age=timedelta(hours=2))
    close_abandoned_runs(db)
    before = db.execute("SELECT * FROM source_runs WHERE id = %s", (run_id,)).fetchone()

    assert finish_run(db, run_id, found=300, new=300) is False
    assert finish_run(db, run_id, error="late failure", error_type="network") is False

    assert db.execute("SELECT * FROM source_runs WHERE id = %s", (run_id,)).fetchone() == before
