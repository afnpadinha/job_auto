import psycopg


def add_source(
    db: psycopg.Connection,
    name: str,
    method: str = "api",
    active: bool = True,
) -> int:
    row = db.execute(
        "INSERT INTO sources (name, kind, method, base_url, active) "
        "VALUES (%s, 'job_board', %s, 'https://x.test', %s) RETURNING id",
        (name, method, active),
    ).fetchone()
    assert row is not None
    return row[0]


def add_run(
    db: psycopg.Connection, source_id: int, hours_ago: float, error: str | None = None
) -> None:
    db.execute(
        "INSERT INTO source_runs (source_id, started_at, finished_at, error, error_type) "
        "VALUES (%(id)s, now() - make_interval(hours => %(h)s), "
        "now() - make_interval(hours => %(h)s), %(error)s, %(error_type)s)",
        # the schema requires error and error_type together
        {"id": source_id, "h": hours_ago, "error": error, "error_type": "other" if error else None},
    )


def health(db: psycopg.Connection, name: str) -> dict[str, object]:
    cur = db.execute("SELECT * FROM source_health WHERE name = %s", (name,))
    row = cur.fetchone()
    assert row is not None
    columns = [col.name for col in cur.description or []]
    return dict(zip(columns, row, strict=True))


def test_never_run_source_is_due(db: psycopg.Connection) -> None:
    add_source(db, "demo")
    row = health(db, "demo")
    assert row["is_due"] is True
    assert row["last_run_at"] is None
    assert row["consecutive_failures"] == 0


def test_recent_run_is_not_due(db: psycopg.Connection) -> None:
    add_run(db, add_source(db, "demo"), hours_ago=1)
    assert health(db, "demo")["is_due"] is False


def test_run_older_than_fetch_every_is_due(db: psycopg.Connection) -> None:
    add_run(db, add_source(db, "demo"), hours_ago=7)  # default fetch_every is 6 hours
    assert health(db, "demo")["is_due"] is True


def test_inactive_source_is_never_due(db: psycopg.Connection) -> None:
    add_source(db, "demo", active=False)
    assert health(db, "demo")["is_due"] is False


def test_paste_source_is_never_due(db: psycopg.Connection) -> None:
    add_source(db, "demo", method="paste")
    assert health(db, "demo")["is_due"] is False


def test_consecutive_failures_count_since_the_last_success(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    add_run(db, source_id, hours_ago=10)
    add_run(db, source_id, hours_ago=9, error="boom")
    add_run(db, source_id, hours_ago=8)
    add_run(db, source_id, hours_ago=7, error="boom")
    add_run(db, source_id, hours_ago=6, error="boom")
    row = health(db, "demo")
    assert row["consecutive_failures"] == 2
    assert row["last_success_at"] is not None


def test_never_succeeded_counts_every_failure(db: psycopg.Connection) -> None:
    source_id = add_source(db, "demo")
    for hours_ago in (9, 8, 7):
        add_run(db, source_id, hours_ago=hours_ago, error="boom")
    row = health(db, "demo")
    assert row["consecutive_failures"] == 3
    assert row["last_success_at"] is None
