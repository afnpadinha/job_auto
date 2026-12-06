"""Tests for the careers search experiment, on made-up companies. No network.

Run with: uv run pytest experiments
"""

import csv
from pathlib import Path
from typing import Any

import pytest
import search_careers as sc
from search_alerts import KEY_VARIABLE, Hit, SearchResult

from job_scout.http import HttpError


def hit(url: str, title: str = "Careers") -> Hit:
    """A search result for a link."""
    return Hit(title=title, url=url, domain=sc.domain_of(url))


# ---- labelling a result ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "title", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/123-dev", "Dev", "board"),
        ("https://acme.recruitee.com/o/dev", "Dev", "board"),
        ("https://jobs.workable.com/view/abc", "Dev", "ats other"),
        ("https://www.acme.example/careers", "Careers at Acme", "own careers page"),
        ("https://www.acme.example/about", "Karriere bei Acme", "own careers page"),
        ("https://www.acme.example/about", "About Acme", "own site"),
        ("https://www.unrelated.example/acme-jobs", "Acme jobs", "other"),
    ],
)
def test_a_result_is_labelled_by_where_it_is_and_what_it_looks_like(
    url: str, title: str, expected: str
) -> None:
    """Hiring-system boards, the company's careers page, its site, or something else."""
    assert sc.kind_of(hit(url, title), "Acme GmbH") == expected


# ---- what identifies a place on the web ------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/123-dev", "https://jobs.ashbyhq.com/acme"),
        ("https://jobs.ashbyhq.com/acme", "https://jobs.ashbyhq.com/acme"),
        ("https://jobs.lever.co/acme/abc-1", "https://jobs.lever.co/acme"),
        ("https://acme.recruitee.com/o/dev", "https://acme.recruitee.com"),
        ("https://www.acme.com/careers/dev", "acme.com"),
        ("https://careers.acme.com", "acme.com"),
        ("https://jobs.acme.co.uk/x", "acme.co.uk"),
    ],
)
def test_two_links_of_one_board_or_one_site_have_the_same_key(url: str, expected: str) -> None:
    """A board is told by its list page, a company's own site by its registered domain."""
    assert sc.site_key(url) == expected


def test_a_hiring_system_page_with_no_company_in_it_has_no_key() -> None:
    """The cross-company site of Workable is not a company's board."""
    assert sc.site_key("https://jobs.workable.com/view/abc") is None


def test_a_link_without_a_host_has_no_key() -> None:
    """Nothing to compare."""
    assert sc.site_key("not a link") is None


# ---- comparing with what we know -------------------------------------------------------------

ACME_BOARD = "https://jobs.ashbyhq.com/acme"


def test_the_first_result_can_be_the_right_place() -> None:
    """Rank one on the known board."""
    hits = [hit("https://jobs.ashbyhq.com/acme/1"), hit("https://other.example/x")]

    assert sc.agreement(hits, {ACME_BOARD}) == (True, True)


def test_the_right_place_can_be_lower_in_the_results() -> None:
    """Right within the first few, but not first."""
    hits = [hit("https://other.example/x"), hit("https://jobs.ashbyhq.com/acme/1")]

    assert sc.agreement(hits, {ACME_BOARD}) == (False, True)


def test_a_right_place_beyond_the_first_few_does_not_count() -> None:
    """Only the top results are looked at."""
    hits = [hit(f"https://other{n}.example/x") for n in range(sc.NEAR_THE_TOP)]
    hits.append(hit("https://jobs.ashbyhq.com/acme/1"))

    assert sc.agreement(hits, {ACME_BOARD}) == (False, False)


def test_nothing_agrees_when_nothing_is_known_or_found() -> None:
    """No known place, or no result at all."""
    assert sc.agreement([hit("https://jobs.ashbyhq.com/acme/1")], set()) == (False, False)
    assert sc.agreement([], {ACME_BOARD}) == (False, False)


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [
        (["other", "board"], "careers page"),
        (["own careers page"], "careers page"),
        (["own site", "other"], "company site only"),
        (["other", "ats other"], "none"),
        ([], "none"),
    ],
)
def test_a_company_is_summed_up_by_its_best_result(kinds: list[str], expected: str) -> None:
    """A careers page beats a company site, which beats nothing."""
    assert sc.verdict_of(kinds) == expected


# ---- reading the inputs ----------------------------------------------------------------------


def write_rows(path: Path, companies: list[tuple[str, str]]) -> None:
    """Write a job rows file: (job id, company)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["linkedin_job_id", "title", "company", "city"])
        for job_id, company in companies:
            writer.writerow([job_id, "Dev", company, "Berlin"])


def test_a_company_with_several_jobs_is_searched_once(tmp_path: Path) -> None:
    """Names are compared without case, accents or punctuation."""
    arbeitnow = tmp_path / "arbeitnow_rows.csv"
    linkedin = tmp_path / "linkedin_rows.csv"
    write_rows(arbeitnow, [("a1", "Acme GmbH"), ("a2", "ACME  GmbH"), ("a3", "Beta AG")])
    write_rows(linkedin, [("l1", "acme gmbh"), ("l2", "")])

    companies = sc.read_companies([arbeitnow, linkedin])

    assert [c.name for c in companies] == ["Acme GmbH", "Beta AG"]
    assert companies[0].job_keys == (("arbeitnow", "a1"), ("arbeitnow", "a2"), ("linkedin", "l1"))


PAGES = [
    {
        "origin": "arbeitnow",
        "id": "a1",
        "company": "Acme GmbH",
        "url": "https://jobs.ashbyhq.com/acme/1",
    },
    {
        "origin": "linkedin",
        "id": "l1",
        "company": "Acme GmbH",
        "url": "https://www.acme.example/jobs/2",
    },
    {"origin": "linkedin", "id": "l2", "company": "Beta AG", "url": "https://jobs.lever.co/beta/3"},
]


def test_the_known_places_of_a_company_are_the_sites_of_its_found_pages() -> None:
    """One company can have several, such as a board and its own site."""
    known = sc.known_sites(PAGES, verified=None)

    assert known == {
        "acme gmbh": {ACME_BOARD, "acme.example"},
        "beta ag": {"https://jobs.lever.co/beta"},
    }


def test_only_confirmed_pages_are_the_truth_when_a_table_says_which() -> None:
    """A page the check did not confirm is left out."""
    known = sc.known_sites(PAGES, verified={("arbeitnow", "a1")})

    assert known == {"acme gmbh": {ACME_BOARD}}


def test_the_confirmed_jobs_are_read_from_the_page_check_table(tmp_path: Path) -> None:
    """Only the rows whose verdict starts with VERIFIED."""
    table = tmp_path / "page_results.csv"
    with table.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "origin", "verdict"])
        writer.writerow(["a1", "arbeitnow", "VERIFIED: right job, live"])
        writer.writerow(["a2", "arbeitnow", "dead: HTTP 404"])

    assert sc.read_verified(table) == {("arbeitnow", "a1")}
    assert sc.read_verified(tmp_path / "missing.csv") is None


# ---- the whole run (the search service is faked) ---------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An experiments folder with made-up rows and no earlier results."""
    write_rows(tmp_path / "arbeitnow_rows.csv", [("a1", "Acme GmbH"), ("a2", "Beta AG")])
    write_rows(tmp_path / "out" / "linkedin_rows.csv", [("l1", "Gamma SE")])
    monkeypatch.setattr(sc, "HERE", tmp_path)
    monkeypatch.setattr(sc, "candidates", lambda: [PAGES[0] | {"company": "Acme GmbH"}])
    monkeypatch.setenv(KEY_VARIABLE, "test-key")
    monkeypatch.setattr(
        "sys.argv",
        [
            "search_careers.py",
            "--out",
            str(tmp_path / "out" / "r.csv"),
            "--verified",
            str(tmp_path / "out" / "none.csv"),
        ],
    )
    return tmp_path


def test_a_run_labels_every_result_and_counts_the_right_places(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Acme's search finds its board first, so it counts as right; the others are not known."""
    sent: list[dict[str, Any]] = []

    def fake_search(client: object, key: str, payload: dict[str, Any]) -> SearchResult:
        sent.append(payload)
        if payload["query"].startswith("Acme"):
            return SearchResult([hit("https://jobs.ashbyhq.com/acme/9")], tokens=1)
        return SearchResult([hit("https://www.unrelated.example/x")], tokens=1)

    monkeypatch.setattr(sc, "search", fake_search)

    assert sc.main() == 0

    assert [p["query"] for p in sent] == [
        "Acme GmbH careers",
        "Beta AG careers",
        "Gamma SE careers",
    ]
    assert all("excludeDomains" in p for p in sent)  # job boards are left out
    shown = capsys.readouterr().out
    assert "companies searched: 3" in shown
    assert "compared with a page we already know (1 companies)" in shown
    assert "first result is the right place:        1" in shown
    with (folder / "out" / "r.csv").open(newline="") as handle:
        assert [row["kind"] for row in csv.DictReader(handle)] == ["board", "other", "other"]


def test_a_limit_stops_the_run_and_keeps_what_was_found(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A 429 ends the run with exit code 1, and the results so far are still written."""
    calls = []

    def fake_search(client: object, key: str, payload: dict[str, Any]) -> SearchResult:
        calls.append(payload)
        if len(calls) == 2:
            raise HttpError("status", "limit", status=429)
        return SearchResult([hit("https://jobs.ashbyhq.com/acme/9")], tokens=1)

    monkeypatch.setattr(sc, "search", fake_search)

    assert sc.main() == 1

    assert len(calls) == 2  # nothing was asked after the limit
    assert "companies searched: 1" in capsys.readouterr().out
    assert (folder / "out" / "r.csv").exists()


def test_a_failed_search_is_skipped_and_the_run_goes_on(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An error that is not a limit costs one company, not the run."""
    calls = []

    def fake_search(client: object, key: str, payload: dict[str, Any]) -> SearchResult:
        calls.append(payload)
        if len(calls) == 1:
            raise HttpError("network", "boom")
        return SearchResult([], tokens=0)

    monkeypatch.setattr(sc, "search", fake_search)

    assert sc.main() == 0

    assert len(calls) == 3
    assert "companies searched: 2" in capsys.readouterr().out


def test_without_a_key_nothing_is_searched(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The exit code says what is missing, and the search is never called."""
    monkeypatch.delenv(KEY_VARIABLE)
    monkeypatch.setattr(sc, "search", lambda *a: pytest.fail("searched without a key"))

    assert sc.main() == 2
