"""Tests for himalayas_rows.py: made-up answers from a fake Himalayas, no network."""

import csv
from pathlib import Path
from typing import Any

import httpx
import pytest
from himalayas_rows import (
    ANYWHERE,
    fetch_himalayas,
    himalayas_rows,
    left_out_by_the_gate,
    read_known,
    run,
)

DEV = ["Developer"]


ENGLISH = (
    "<p>We are looking for an experienced engineer to join our team and build reliable software "
    "for our customers. You will work with a friendly team and write clean, tested code.</p>"
)
SPANISH = (
    "<p>Buscamos un consultor con experiencia para unirse a nuestro equipo y trabajar con nuestros "
    "clientes en proyectos de gran tamaño. Ofrecemos un ambiente de trabajo flexible.</p>"
)


def hi(
    title: str,
    company: str,
    *,
    places: Any = None,
    parents: Any = None,
    description: str = ENGLISH,
) -> dict[str, Any]:
    """A Himalayas job as the API gives it."""
    return {
        "description": description,
        "title": title,
        "companyName": company,
        "locationRestrictions": ["Spain", "Chile"] if places is None else places,
        "parentCategories": DEV if parents is None else parents,
    }


def read_rows(path: Path) -> list[dict[str, str]]:
    """The rows of a written file."""
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


# ---- Himalayas rows -----------------------------------------------------------------------


def test_himalayas_rows_keep_developer_jobs_with_their_places_as_the_city() -> None:
    """Himalayas rows keep developer jobs with their places as the city."""
    items = [hi("Python Dev", "Acme"), hi("Nurse", "Clinic", parents=["Healthcare"])]

    rows = himalayas_rows(items, set(), 10, ("Developer",))

    assert rows == [["hi001", "Python Dev", "Acme", "Spain, Chile"]]


def test_a_himalayas_job_open_nowhere_in_particular_is_remote() -> None:
    """A himalayas job open nowhere in particular is remote."""
    rows = himalayas_rows([hi("Dev", "Acme", places=[])], set(), 10, ("Developer",))

    assert rows[0][3] == ANYWHERE


def test_himalayas_rows_stop_at_the_limit_and_skip_repeats_and_known_jobs() -> None:
    """Himalayas rows stop at the limit and skip repeats and known jobs."""
    items = [hi("A", "X"), hi("a", "x"), hi("B", "Y"), hi("C", "Z"), hi("D", "W")]

    rows = himalayas_rows(items, {("c", "z")}, 2, ("Developer",))

    assert [row[1] for row in rows] == ["A", "B"]


@pytest.mark.parametrize(
    "item",
    [
        "not a job",
        None,
        hi("", "Acme"),
        hi("Dev", ""),
        hi("Dev", "Acme", parents="Developer"),
        hi("Dev", "Acme", parents=None) | {"parentCategories": None},
    ],
)
def test_himalayas_rows_skip_what_is_not_a_usable_job(item: Any) -> None:
    """Himalayas rows skip what is not a usable job."""
    assert himalayas_rows([item], set(), 10, ("Developer",)) == []


# ---- known jobs ---------------------------------------------------------------------------


def test_known_jobs_are_read_from_every_rows_file_of_a_folder(tmp_path: Path) -> None:
    """Known jobs are read from every rows file of a folder."""
    for name, title in (("a_rows.csv", "One"), ("b_rows.csv", "Two"), ("other.csv", "Ignored")):
        (tmp_path / name).write_text(
            f"linkedin_job_id,title,company,city\nx,{title},Acme,Y\n", "utf-8"
        )

    assert read_known(tmp_path) == {("one", "acme"), ("two", "acme")}


def test_no_known_folder_or_a_missing_one_means_nothing_is_known(tmp_path: Path) -> None:
    """No known folder or a missing one means nothing is known."""
    assert read_known(None) == set()
    assert read_known(tmp_path / "missing") == set()


# ---- fetching -----------------------------------------------------------------------------


class Fake:
    """A fake Himalayas: pages of jobs by cursor."""

    def __init__(self, pages: list[list[dict[str, Any]]], *, fail: bool = False) -> None:
        """Set the pages Himalayas gives and whether it fails."""
        self.pages, self.fail = pages, fail
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request and remember its address."""
        self.calls.append(str(request.url))
        if self.fail:
            return httpx.Response(500)
        index = int(request.url.params.get("cursor", "0"))
        more = index + 1 < len(self.pages)
        body = {"jobs": self.pages[index], "nextCursor": str(index + 1) if more else None}
        return httpx.Response(200, json=body)

    def client(self) -> httpx.Client:
        """A client that talks to this fake."""
        return httpx.Client(transport=httpx.MockTransport(self))


def test_himalayas_is_read_page_by_page_until_enough_jobs() -> None:
    """Himalayas is read page by page until enough jobs."""
    fake = Fake([[hi("A", "X")] * 2, [hi("B", "Y")] * 2, [hi("C", "Z")] * 2])

    items = fetch_himalayas(fake.client(), 3, pause=0)

    assert items is not None and len(items) == 4
    assert len(fake.calls) == 2


def test_himalayas_stops_when_there_is_no_next_cursor() -> None:
    """Himalayas stops when there is no next cursor."""
    fake = Fake([[hi("A", "X")]])

    items = fetch_himalayas(fake.client(), 100, pause=0)

    assert items is not None and len(items) == 1
    assert len(fake.calls) == 1


def test_himalayas_that_does_not_answer_gives_none_and_one_that_fails_late_gives_what_it_had() -> (
    None
):
    """Himalayas that does not answer gives none and one that fails late gives what it had."""
    assert fetch_himalayas(Fake([[]], fail=True).client(), 10, pause=0) is None

    class Late(Fake):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.params.get("cursor"):
                return httpx.Response(500)
            return super().__call__(request)

    items = fetch_himalayas(Late([[hi("A", "X")], [hi("B", "Y")]]).client(), 100, pause=0)
    assert items is not None and len(items) == 1


def test_himalayas_answering_with_something_else_gives_none() -> None:
    """Himalayas answering with something else gives none."""
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=["no"])))

    assert fetch_himalayas(client, 10, pause=0) is None


# ---- run ----------------------------------------------------------------------------------


def test_run_writes_the_rows_file(tmp_path: Path) -> None:
    """Run writes the rows file."""
    fake = Fake([[hi("Dev", "Acme")]])

    code = run(fake.client(), tmp_path, 10, pause=0)

    assert code == 0
    assert read_rows(tmp_path / "himalayas_rows.csv") == [
        {
            "linkedin_job_id": "hi001",
            "title": "Dev",
            "company": "Acme",
            "city": "Spain, Chile",
            "board_url": "",
        }
    ]


def test_run_again_keeps_the_file_and_asks_nothing(tmp_path: Path) -> None:
    """Run again keeps the file and asks nothing."""
    fake = Fake([[hi("Dev", "Acme")]])
    run(fake.client(), tmp_path, 10, pause=0)
    before = len(fake.calls)

    code = run(fake.client(), tmp_path, 10, pause=0)

    assert code == 2
    assert len(fake.calls) == before


def test_overwrite_fetches_again(tmp_path: Path) -> None:
    """Overwrite fetches again."""
    fake = Fake([[hi("Dev", "Acme")]])
    run(fake.client(), tmp_path, 10, pause=0)
    fake.calls.clear()

    assert run(fake.client(), tmp_path, 10, overwrite=True, pause=0) == 0
    assert len(fake.calls) == 1


def test_run_skips_jobs_known_from_another_folder(tmp_path: Path) -> None:
    """Run skips jobs known from another folder."""
    known = tmp_path / "old"
    known.mkdir()
    (known / "x_rows.csv").write_text("linkedin_job_id,title,company,city\nz,Dev,Acme,Y\n", "utf-8")
    fake = Fake([[hi("Dev", "Acme"), hi("Ops Dev", "Acme")]])

    run(fake.client(), tmp_path / "out", 10, known_folder=known, pause=0)

    assert [row["title"] for row in read_rows(tmp_path / "out" / "himalayas_rows.csv")] == [
        "Ops Dev"
    ]


def test_if_himalayas_does_not_answer_nothing_is_written(tmp_path: Path) -> None:
    """If Himalayas does not answer nothing is written."""
    code = run(Fake([[]], fail=True).client(), tmp_path, 10, pause=0)

    assert code == 1
    assert not (tmp_path / "himalayas_rows.csv").exists()


def test_himalayas_waits_between_pages_and_not_after_the_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Himalayas waits between pages and not after the last."""
    waits: list[float] = []
    monkeypatch.setattr("himalayas_rows.time.sleep", waits.append)
    fake = Fake([[hi("A", "X")], [hi("B", "Y")], [hi("C", "Z")]])

    fetch_himalayas(fake.client(), 100, pause=1.5)

    assert waits == [1.5, 1.5]


# ---- the language gate ---------------------------------------------------------------------


def test_with_the_gate_a_job_in_another_language_is_left_out() -> None:
    """With the gate a job in another language is left out."""
    items = [hi("Consultor SAP", "Pontual", description=SPANISH), hi("Python Dev", "Acme")]

    rows = himalayas_rows(items, set(), 10, ("Developer",), english_only=True)

    assert [row[2] for row in rows] == ["Acme"]


def test_without_the_gate_every_language_is_kept() -> None:
    """Without the gate every language is kept."""
    items = [hi("Consultor SAP", "Pontual", description=SPANISH), hi("Python Dev", "Acme")]

    rows = himalayas_rows(items, set(), 10, ("Developer",))

    assert [row[2] for row in rows] == ["Pontual", "Acme"]


def test_the_gate_comes_before_the_limit() -> None:
    """The gate comes before the limit."""
    items = [hi("Consultor", "Pontual", description=SPANISH), hi("Dev", "Acme"), hi("Dev2", "Beta")]

    rows = himalayas_rows(items, set(), 1, ("Developer",), english_only=True)

    assert [row[2] for row in rows] == ["Acme"]


def test_the_gate_count_is_only_for_the_wanted_categories() -> None:
    """The gate count is only for the wanted categories."""
    items = [
        hi("Consultor", "Pontual", description=SPANISH),
        hi("Consultor", "Other", description=SPANISH, parents=["Healthcare"]),
        hi("Dev", "Acme"),
        "not a job",
    ]

    assert left_out_by_the_gate(items, ("Developer",)) == 1


def test_run_applies_the_gate_and_says_how_many_it_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Run applies the gate and says how many it left out."""
    fake = Fake([[hi("Consultor SAP", "Pontual", description=SPANISH), hi("Dev", "Acme")]])

    run(fake.client(), tmp_path, 10, pause=0)

    assert [row["company"] for row in read_rows(tmp_path / "himalayas_rows.csv")] == ["Acme"]
    assert (
        "Language gate: 1 jobs in the wanted categories are not English" in capsys.readouterr().out
    )


def test_run_keeps_every_language_when_asked(tmp_path: Path) -> None:
    """Run keeps every language when asked."""
    fake = Fake([[hi("Consultor SAP", "Pontual", description=SPANISH), hi("Dev", "Acme")]])

    run(fake.client(), tmp_path, 10, english_only=False, pause=0)

    assert len(read_rows(tmp_path / "himalayas_rows.csv")) == 2
