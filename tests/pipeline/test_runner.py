"""The runner loop: file sync, crash tolerance and stopping. No network, no sleeping.

The loop is driven with fake cycles. Threads are coordinated with events, so the tests
wait for things to happen instead of guessing how long they take.
"""

import os
import signal
from collections.abc import Iterator
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import httpx
import psycopg
import pytest

from job_scout.pipeline import runner
from job_scout.pipeline.runner import run_forever, run_once, stop_on_signals, sync_sources_file
from job_scout.pipeline.worker import CycleReport

NO_DATABASE = "postgresql://nobody@127.0.0.1:1/none"
REPORT = CycleReport(abandoned=0, results=[], skipped=[])


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as c:
        yield c


def write_sources(tmp_path: Path, *names: str) -> Path:
    lines = [
        f"  - {{name: {name}, kind: job_board, method: api, base_url: 'https://x.test'}}"
        for name in names
    ]
    path = tmp_path / "sources.yaml"
    path.write_text("sources:\n" + "\n".join(lines) + "\n")
    return path


@pytest.fixture
def names(test_db_url: str, schema_loaded: None) -> Iterator[list[str]]:
    """Unique source names, removed again afterwards."""
    prefix = f"runner-{uuid4().hex[:8]}"
    yield [f"{prefix}-{number}" for number in range(2)]
    with psycopg.connect(test_db_url) as conn:
        conn.execute("DELETE FROM sources WHERE name LIKE %s", (f"{prefix}-%",))


def active_sources(test_db_url: str, names: list[str]) -> dict[str, bool]:
    with psycopg.connect(test_db_url) as conn:
        return dict(
            conn.execute(
                "SELECT name, active FROM sources WHERE name = ANY(%s)", (names,)
            ).fetchall()
        )


# --- sync_sources_file -------------------------------------------------------------------


def test_sync_sources_file_puts_the_file_into_the_database_and_commits(
    test_db_url: str, tmp_path: Path, names: list[str]
) -> None:
    assert sync_sources_file(test_db_url, write_sources(tmp_path, *names)) is True

    assert active_sources(test_db_url, names) == {name: True for name in names}  # seen by others


def test_an_edit_to_the_file_is_picked_up_on_the_next_sync(
    test_db_url: str, tmp_path: Path, names: list[str]
) -> None:
    sync_sources_file(test_db_url, write_sources(tmp_path, *names))

    sync_sources_file(test_db_url, write_sources(tmp_path, names[0]))

    assert active_sources(test_db_url, names) == {names[0]: True, names[1]: False}


@pytest.mark.parametrize(
    "content",
    ["sources: [", "sources: []\n", "sources:\n  - {name: x, kind: nope}\n", "[1, 2]\n"],
    ids=["broken yaml", "empty list", "invalid entry", "wrong shape"],
)
def test_a_bad_file_is_refused_without_raising_and_leaves_the_database_alone(
    test_db_url: str, tmp_path: Path, names: list[str], content: str
) -> None:
    sync_sources_file(test_db_url, write_sources(tmp_path, *names))
    (tmp_path / "sources.yaml").write_text(content)

    assert sync_sources_file(test_db_url, tmp_path / "sources.yaml") is False

    assert active_sources(test_db_url, names) == {name: True for name in names}


def test_a_missing_file_is_refused_without_raising(test_db_url: str, tmp_path: Path) -> None:
    assert sync_sources_file(test_db_url, tmp_path / "nope.yaml") is False


def test_a_file_that_is_not_valid_utf8_is_refused_without_raising(tmp_path: Path) -> None:
    path = tmp_path / "sources.yaml"
    path.write_bytes(b"sources: \xff\xfe")

    assert sync_sources_file(NO_DATABASE, path) is False


def test_an_unexpected_error_while_syncing_is_refused_without_raising(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def surprise(path: Path) -> list[object]:
        raise RuntimeError("something nobody planned for")

    monkeypatch.setattr(runner, "load_sources", surprise)

    assert sync_sources_file(NO_DATABASE, tmp_path / "sources.yaml") is False


def test_run_once_still_runs_the_cycle_when_the_file_is_not_valid_utf8(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    path = tmp_path / "sources.yaml"
    path.write_bytes(b"\xff")
    monkeypatch.setattr(runner, "run_cycle", lambda *args: REPORT)

    assert run_once(NO_DATABASE, client, path) is REPORT


def test_an_unreachable_database_is_refused_without_raising(tmp_path: Path) -> None:
    assert sync_sources_file(NO_DATABASE, write_sources(tmp_path, "demo")) is False


# --- run_once ----------------------------------------------------------------------------


def test_run_once_syncs_before_it_runs_the_cycle(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    order: list[str] = []
    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: order.append("sync"))
    monkeypatch.setattr(runner, "run_cycle", lambda *args: order.append("cycle") or REPORT)

    assert run_once("db", client, tmp_path / "s.yaml") is REPORT

    assert order == ["sync", "cycle"]


def test_run_once_runs_the_cycle_even_when_the_file_cannot_be_used(
    client: httpx.Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycles: list[str] = []
    monkeypatch.setattr(runner, "run_cycle", lambda *args: cycles.append("x") or REPORT)

    run_once(NO_DATABASE, client, tmp_path / "missing.yaml")

    assert cycles == ["x"]


def test_run_once_survives_a_crashed_cycle(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    def crash(*args: object) -> CycleReport:
        raise psycopg.OperationalError("the database is down")

    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: True)
    monkeypatch.setattr(runner, "run_cycle", crash)

    assert run_once("db", client, tmp_path / "s.yaml") is None


def test_run_once_passes_the_fetchers_on(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    seen: list[object] = []
    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: True)
    monkeypatch.setattr(runner, "run_cycle", lambda url, c, fetchers: seen.append(fetchers))
    fakes = {"demo": lambda conn, c, source_id, base_url: None}

    run_once("db", client, tmp_path / "s.yaml", fakes)

    assert seen == [fakes]


# --- run_forever -------------------------------------------------------------------------


def test_run_forever_keeps_going_after_a_crashed_cycle(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    stop = Event()
    calls: list[int] = []

    def cycle(*args: object) -> CycleReport:
        calls.append(1)
        if len(calls) == 3:
            stop.set()
        if len(calls) < 3:
            raise RuntimeError("boom")
        return REPORT

    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: True)
    monkeypatch.setattr(runner, "run_cycle", cycle)

    run_forever("db", client, tmp_path / "s.yaml", stop, every_seconds=0)

    assert len(calls) == 3


def test_run_forever_does_not_start_a_cycle_when_already_stopped(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    stop = Event()
    stop.set()
    calls: list[int] = []
    monkeypatch.setattr(runner, "run_once", lambda *args, **kwargs: calls.append(1))

    run_forever("db", client, tmp_path / "s.yaml", stop)

    assert calls == []


def test_a_cycle_that_is_running_when_stop_is_set_is_allowed_to_finish(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    stop = Event()
    cycle_started, cycle_may_end = Event(), Event()
    finished: list[str] = []

    def slow_cycle(*args: object) -> CycleReport:
        cycle_started.set()
        assert cycle_may_end.wait(timeout=10)
        finished.append("cycle")
        return REPORT

    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: True)
    monkeypatch.setattr(runner, "run_cycle", slow_cycle)
    loop = Thread(
        target=run_forever,
        args=("db", client, tmp_path / "s.yaml", stop),
        kwargs={"every_seconds": 3600},
        daemon=True,
    )
    loop.start()
    assert cycle_started.wait(timeout=10)

    stop.set()  # asked to stop while a cycle is running
    assert loop.is_alive()  # the cycle is not cut short
    cycle_may_end.set()
    loop.join(timeout=10)

    assert not loop.is_alive()
    assert finished == ["cycle"]


class AnnouncingEvent(Event):
    """An Event that says when someone starts waiting on it."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = Event()

    def wait(self, timeout: float | None = None) -> bool:
        self.waiting.set()
        return super().wait(timeout)


def test_stopping_ends_the_wait_between_cycles_at_once(
    monkeypatch: pytest.MonkeyPatch, client: httpx.Client, tmp_path: Path
) -> None:
    stop = AnnouncingEvent()
    monkeypatch.setattr(runner, "sync_sources_file", lambda url, path: True)
    monkeypatch.setattr(runner, "run_cycle", lambda *args: REPORT)
    loop = Thread(
        target=run_forever,
        args=("db", client, tmp_path / "s.yaml", stop),
        kwargs={"every_seconds": 3600},
        daemon=True,
    )
    loop.start()
    assert stop.waiting.wait(timeout=10)  # the cycle is over, the loop is in its 3600s wait

    stop.set()
    loop.join(timeout=10)

    assert not loop.is_alive()  # it did not sit out the 3600 seconds


# --- stop_on_signals ---------------------------------------------------------------------


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_stop_on_signals_sets_the_event(signum: signal.Signals) -> None:
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    stop = Event()
    try:
        stop_on_signals(stop)

        os.kill(os.getpid(), signum)

        assert stop.is_set()
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
