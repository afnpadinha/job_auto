"""The rule that no name or alias belongs to two companies (trigger `companies_names_unique`).

The first tests run in a rolled-back transaction. The last ones really commit: two workers add
the same name at the same moment, and exactly one may win.
"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import errors

ROUNDS = 20


def rejects(db: psycopg.Connection, error: type[psycopg.Error], sql: str, params: Any = ()) -> None:
    """Run a statement that the database must refuse, without poisoning the transaction."""
    db.execute("SELECT 1")
    with pytest.raises(error), db.transaction():
        db.execute(sql, params)


def add(db: psycopg.Connection, name: str, aliases: list[str] | None = None) -> int:
    """Insert a company and return its id."""
    row = db.execute(
        "INSERT INTO companies (name, aliases) VALUES (%s, %s) RETURNING id",
        (name, aliases or []),
    ).fetchone()
    assert row is not None
    return row[0]


def name(prefix: str) -> str:
    """A name no other test uses."""
    return f"{prefix}-{uuid4().hex[:8]}"


# ---- what is accepted ----------------------------------------------------------------------


def test_a_company_has_no_aliases_unless_given(db: psycopg.Connection) -> None:
    company = add(db, name("acme"))

    row = db.execute("SELECT aliases FROM companies WHERE id = %s", (company,)).fetchone()

    assert row == ([],)


def test_aliases_are_stored_as_given(db: psycopg.Connection) -> None:
    first, second = name("keywords"), name("studios")
    company = add(db, first, [second, "Keywords Intl1"])

    row = db.execute("SELECT aliases FROM companies WHERE id = %s", (company,)).fetchone()

    assert row == ([second, "Keywords Intl1"],)


def test_different_companies_with_different_names_and_aliases_are_accepted(
    db: psycopg.Connection,
) -> None:
    add(db, name("a"), [name("a-alias")])
    add(db, name("b"), [name("b-alias")])


def test_a_company_can_gain_an_alias_nobody_has(db: psycopg.Connection) -> None:
    company = add(db, name("acme"))
    fresh = name("fresh")

    db.execute("UPDATE companies SET aliases = %s WHERE id = %s", ([fresh], company))

    row = db.execute("SELECT aliases FROM companies WHERE id = %s", (company,)).fetchone()
    assert row == ([fresh],)


def test_an_alias_can_move_from_one_company_to_another_in_one_transaction(
    db: psycopg.Connection,
) -> None:
    shared = name("shared")
    old = add(db, name("old"), [shared])
    new = add(db, name("new"))

    db.execute("UPDATE companies SET aliases = '{}' WHERE id = %s", (old,))
    db.execute("UPDATE companies SET aliases = %s WHERE id = %s", ([shared], new))


def test_changing_something_else_about_a_company_is_not_blocked(db: psycopg.Connection) -> None:
    company = add(db, name("acme"), [name("alias")])

    db.execute("UPDATE companies SET about = 'text' WHERE id = %s", (company,))


# ---- what is refused -----------------------------------------------------------------------


def test_an_alias_that_is_another_companys_name_is_refused(db: psycopg.Connection) -> None:
    taken = name("taken")
    add(db, taken)

    rejects(
        db,
        errors.UniqueViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (name("new"), [taken]),
    )


def test_a_name_that_is_another_companys_alias_is_refused(db: psycopg.Connection) -> None:
    taken = name("taken")
    add(db, name("owner"), [taken])

    rejects(db, errors.UniqueViolation, "INSERT INTO companies (name) VALUES (%s)", (taken,))


def test_an_alias_that_is_another_companys_alias_is_refused(db: psycopg.Connection) -> None:
    taken = name("taken")
    add(db, name("owner"), [taken])

    rejects(
        db,
        errors.UniqueViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (name("new"), [taken]),
    )


@pytest.mark.parametrize("change", [str.upper, str.lower, lambda text: f"  {text}  "])
def test_case_and_outer_spaces_do_not_make_a_name_different(
    db: psycopg.Connection, change: Any
) -> None:
    taken = name("Taken")
    add(db, name("owner"), [taken])

    rejects(
        db,
        errors.UniqueViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (name("new"), [change(taken)]),
    )


def test_adding_a_taken_alias_to_an_existing_company_is_refused(db: psycopg.Connection) -> None:
    taken = name("taken")
    add(db, name("owner"), [taken])
    other = add(db, name("other"))

    rejects(
        db,
        errors.UniqueViolation,
        "UPDATE companies SET aliases = %s WHERE id = %s",
        ([taken], other),
    )


def test_renaming_a_company_to_another_companys_alias_is_refused(db: psycopg.Connection) -> None:
    taken = name("taken")
    add(db, name("owner"), [taken])
    other = add(db, name("other"))

    rejects(
        db, errors.UniqueViolation, "UPDATE companies SET name = %s WHERE id = %s", (taken, other)
    )


def test_an_alias_equal_to_the_companys_own_name_is_refused(db: psycopg.Connection) -> None:
    own = name("own")

    rejects(
        db,
        errors.UniqueViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (own, [own.upper()]),
    )


def test_the_same_alias_twice_in_one_list_is_refused(db: psycopg.Connection) -> None:
    twice = name("twice")

    rejects(
        db,
        errors.UniqueViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (name("acme"), [twice, f" {twice.upper()}"]),
    )


@pytest.mark.parametrize("bad", [[""], ["   "], [None], ["ok-alias", ""]])
def test_an_empty_alias_is_refused(db: psycopg.Connection, bad: list[Any]) -> None:
    rejects(
        db,
        errors.CheckViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
        (name("acme"), bad),
    )


def test_a_missing_list_of_aliases_is_refused(db: psycopg.Connection) -> None:
    rejects(
        db,
        errors.NotNullViolation,
        "INSERT INTO companies (name, aliases) VALUES (%s, NULL)",
        (name("acme"),),
    )


def test_the_refusal_names_the_company_so_the_log_says_which(db: psycopg.Connection) -> None:
    taken, new = name("taken"), name("new")
    add(db, taken)
    db.execute("SELECT 1")

    with pytest.raises(errors.UniqueViolation, match=new), db.transaction():
        db.execute("INSERT INTO companies (name, aliases) VALUES (%s, %s)", (new, [taken]))


# ---- two workers at the same moment (these tests really commit) ---------------------------


@pytest.fixture
def prefix(test_db_url: str, schema_loaded: None) -> Iterator[str]:
    """A prefix for the names of this test, and the clean-up of the companies it committed."""
    value = f"race-{uuid4().hex[:8]}"
    yield value
    with psycopg.connect(test_db_url) as conn:
        conn.execute("DELETE FROM companies WHERE name LIKE %s", (f"{value}%",))


def race(test_db_url: str, statements: list[tuple[str, tuple[Any, ...]]]) -> list[str]:
    """Run each statement on its own connection, all released at once. Returns what happened."""
    barrier = Barrier(len(statements))

    def work(statement: tuple[str, tuple[Any, ...]]) -> str:
        sql, params = statement
        with psycopg.connect(test_db_url) as conn:
            barrier.wait()
            try:
                conn.execute(sql, params)
            except psycopg.errors.UniqueViolation:
                return "refused"
            return "saved"

    with ThreadPoolExecutor(max_workers=len(statements)) as pool:
        return list(pool.map(work, statements))


def test_two_companies_given_the_same_alias_at_once_one_wins(test_db_url: str, prefix: str) -> None:
    sql = "INSERT INTO companies (name, aliases) VALUES (%s, %s)"
    for round_number in range(ROUNDS):
        alias = f"{prefix}-alias-{round_number}"

        outcomes = race(
            test_db_url,
            [
                (sql, (f"{prefix}-a-{round_number}", [alias])),
                (sql, (f"{prefix}-b-{round_number}", [alias])),
            ],
        )

        assert sorted(outcomes) == ["refused", "saved"]


def test_a_company_named_like_an_alias_being_added_at_once_one_wins(
    test_db_url: str, prefix: str
) -> None:
    for round_number in range(ROUNDS):
        shared = f"{prefix}-shared-{round_number}"

        outcomes = race(
            test_db_url,
            [
                ("INSERT INTO companies (name) VALUES (%s)", (shared,)),
                (
                    "INSERT INTO companies (name, aliases) VALUES (%s, %s)",
                    (f"{prefix}-other-{round_number}", [shared]),
                ),
            ],
        )

        assert sorted(outcomes) == ["refused", "saved"]


def test_companies_with_different_names_never_wait_on_each_other_or_fail(
    test_db_url: str, prefix: str
) -> None:
    sql = "INSERT INTO companies (name, aliases) VALUES (%s, %s)"
    for round_number in range(ROUNDS):
        outcomes = race(
            test_db_url,
            [
                (sql, (f"{prefix}-a-{round_number}", [f"{prefix}-a-alias-{round_number}"])),
                (sql, (f"{prefix}-b-{round_number}", [f"{prefix}-b-alias-{round_number}"])),
            ],
        )

        assert outcomes == ["saved", "saved"]
