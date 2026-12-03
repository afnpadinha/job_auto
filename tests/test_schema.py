import psycopg


def test_schema_creates_all_tables(db: psycopg.Connection) -> None:
    row = db.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
    ).fetchone()
    assert row == (23,)


def test_can_write_and_read_a_row(db: psycopg.Connection) -> None:
    db.execute(
        "INSERT INTO profile (name, label) VALUES (%s, %s)",
        ("Test User", "test-variant"),
    )
    row = db.execute("SELECT name FROM profile WHERE label = %s", ("test-variant",)).fetchone()
    assert row == ("Test User",)
