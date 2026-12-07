"""Tests for run_chain.py, with a fake search service and a fake internet. No network.

Run with: uv run pytest experiments
"""

import csv
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from check_mailbox import MailboxError
from fakes import Server, job_page, lever_list
from fresh_arbeitnow_rows import API_URL
from himalayas_rows import HIMALAYAS_URL
from run_chain import (
    CHAIN_FIELDS,
    NOT_LOOKED_FOR,
    NOT_MEASURED,
    PAGE_KINDS,
    SOLVED_BY_CAREERS,
    SOLVED_BY_GUESS,
    SOLVED_BY_HOP,
    SOLVED_BY_SEARCH,
    Inputs,
    Progress,
    chain_report,
    chain_rows,
    check_page,
    origins,
    page_kind,
    prepare,
    read_jobs,
    read_table,
    report,
    results_path,
    run,
    run_all,
    saved_rows,
    write_table,
)

from job_scout.apply_link.careers import FOUND, NO_START, NOT_LISTED, Job
from job_scout.apply_link.judge import RECORD_NOTE
from job_scout.apply_link.search import Hit, SearchResult
from job_scout.apply_link.web import HostPacer, Robots, SiteLimits
from job_scout.http import HttpError
from job_scout.sources.linkedin import AlertJob

ROWS = (
    "linkedin_job_id,title,company,city\n"
    "an001,Python Developer,Acme,Hamburg\n"
    "an002,Data Engineer,Beta,Berlin\n"
    "an003,Cook,Gamma,Wien\n"
)
ACME_PAGE = "https://jobs.lever.co/acme/1"
BETA_FEED = "https://api.lever.co/v0/postings/beta?mode=json"
BETA_PAGE = "https://jobs.lever.co/acme/0"  # the address lever_list gives its first job


class FakeSearch:
    """A search service that answers by the words of the query, and counts the calls."""

    def __init__(self, answers: dict[str, list[Hit]], fail_on_call: int | None = None) -> None:
        """`answers` maps a word of the query to the results; `fail_on_call` makes a 429."""
        self.answers = answers
        self.fail_on_call = fail_on_call
        self.queries: list[str] = []

    def __call__(self, payload: dict[str, Any]) -> SearchResult:
        """Answer one search."""
        if self.fail_on_call is not None and len(self.queries) >= self.fail_on_call:
            raise HttpError("status", "limit", status=429)
        query = payload["query"]
        self.queries.append(query)
        for word, hits in self.answers.items():
            if word in query:
                return SearchResult(hits, 0)
        return SearchResult([], 0)

    def careers_calls(self) -> list[str]:
        """The queries that were company searches."""
        return [q for q in self.queries if q.endswith(" careers")]

    def job_calls(self) -> list[str]:
        """The queries that were job searches."""
        return [q for q in self.queries if not q.endswith(" careers")]


def hit(url: str, title: str = "") -> Hit:
    """A search result on the address's own host."""
    return Hit(title or "Result", url, httpx.URL(url).host)


ANSWERS = {
    "Python Developer": [hit(ACME_PAGE, "Python Developer - Acme")],
    "Beta careers": [hit("https://jobs.lever.co/beta/9", "Beta jobs")],
}
PAGES = {
    ACME_PAGE: job_page(),
    BETA_FEED: lever_list("Data Engineer"),
    BETA_PAGE: job_page(title="Data Engineer", city="Berlin", company="Beta"),
}


def clients(pages: dict[str, Any]) -> tuple[httpx.Client, httpx.Client, Server]:
    """The two clients of `run` (pages with redirects, lists without), on one fake internet."""
    server = Server(pages)
    transport = httpx.MockTransport(server)
    return (
        httpx.Client(transport=transport, follow_redirects=True),
        httpx.Client(transport=transport),
        server,
    )


def folder_with_rows(tmp_path: Path, rows: str = ROWS) -> Path:
    """A data set folder holding only the Arbeitnow rows."""
    source = tmp_path / "given.csv"
    source.write_text(rows, encoding="utf-8")
    folder = tmp_path / "old"
    prepare(folder, source, None)
    return folder


def run_set(
    folder: Path,
    search: FakeSearch | None,
    pages: dict[str, Any] | None = None,
    guess: bool = False,
) -> tuple:
    """Run the chain with no waiting. Returns (exit code, the fake internet)."""
    page_client, fetch_client, server = clients(PAGES if pages is None else pages)
    code = run(folder, search, page_client, fetch_client, pause=0, guess=guess)
    return code, server


# ---- the whole chain -----------------------------------------------------------------------


def test_each_step_solves_what_the_one_before_left_and_the_rest_says_why(tmp_path: Path) -> None:
    """Each step solves what the one before left and the rest says why."""
    folder = folder_with_rows(tmp_path)

    code, _ = run_set(folder, FakeSearch(ANSWERS))

    assert code == 0
    lines = {row["id"]: row for row in read_table(folder / "chain_results.csv")}
    assert lines["an001"]["solved_by"] == SOLVED_BY_SEARCH
    assert lines["an001"]["final_url"] == ACME_PAGE
    assert lines["an002"]["solved_by"] == SOLVED_BY_CAREERS
    assert lines["an002"]["final_url"] == BETA_PAGE
    assert lines["an003"]["solved_by"] == ""
    assert lines["an003"]["why_not"] == NO_START
    assert lines["an003"]["job_search"] == "no page from the job search"


def test_the_careers_search_is_made_only_for_companies_of_unsolved_jobs(tmp_path: Path) -> None:
    """The careers search is made only for companies of unsolved jobs."""
    folder = folder_with_rows(tmp_path)
    search = FakeSearch(ANSWERS)

    run_set(folder, search)

    assert sorted(search.careers_calls()) == ["Beta careers", "Gamma careers"]
    assert len(search.job_calls()) == 3


def test_a_job_solved_by_the_page_check_is_never_looked_for_on_a_careers_page(
    tmp_path: Path,
) -> None:
    """A job solved by the page check is never looked for on a careers page."""
    folder = folder_with_rows(tmp_path)

    run_set(folder, FakeSearch(ANSWERS))

    found = {row["id"] for row in read_table(folder / "found_results.csv")}
    assert found == {"an002", "an003"}


def test_every_step_leaves_its_table(tmp_path: Path) -> None:
    """Every step leaves its table."""
    folder = folder_with_rows(tmp_path)

    run_set(folder, FakeSearch(ANSWERS))

    for name in (
        "arbeitnow_results.csv", "page_results.csv",
        "careers_results.csv", "found_results.csv", "chain_results.csv",
    ):  # fmt: skip
        assert (folder / name).exists(), name
    assert not (folder / "linkedin_results.csv").exists()  # no LinkedIn rows, no table for them
    assert list(folder.glob("*.partial.jsonl")) == []


def test_running_again_makes_no_search_and_no_request(tmp_path: Path) -> None:
    """Running again makes no search and no request."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS))
    search = FakeSearch(ANSWERS)

    code, server = run_set(folder, search)

    assert code == 0
    assert search.queries == []
    assert server.asked == []


def test_redo_runs_everything_again(tmp_path: Path) -> None:
    """Redo runs everything again."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS))
    search = FakeSearch(ANSWERS)
    page_client, fetch_client, _ = clients(PAGES)

    code = run(folder, search, page_client, fetch_client, redo=True, pause=0, guess=False)

    assert code == 0
    assert len(search.queries) == 5
    assert read_jobs(folder)  # the rows survive


def test_without_a_search_key_nothing_runs_and_the_exit_code_says_so(tmp_path: Path) -> None:
    """Without a search key nothing runs and the exit code says so."""
    folder = folder_with_rows(tmp_path)

    code, server = run_set(folder, None)

    assert code == 2
    assert server.asked == []
    assert not (folder / "arbeitnow_results.csv").exists()


def test_a_data_set_with_no_jobs_is_refused(tmp_path: Path) -> None:
    """A data set with no jobs is refused."""
    folder = folder_with_rows(tmp_path, rows="linkedin_job_id,title,company,city\n")

    code, _ = run_set(folder, FakeSearch(ANSWERS))

    assert code == 2


# ---- a limit in the middle -----------------------------------------------------------------


def test_a_limit_in_the_job_search_stops_the_run_and_keeps_what_was_done(tmp_path: Path) -> None:
    """A limit in the job search stops the run and keeps what was done."""
    folder = folder_with_rows(tmp_path)

    code, server = run_set(folder, FakeSearch(ANSWERS, fail_on_call=2))

    assert code == 1
    assert server.asked == []
    assert (folder / "job_search.partial.jsonl").exists()
    assert not (folder / "arbeitnow_results.csv").exists()
    assert not (folder / "chain_results.csv").exists()


def test_after_a_limit_the_same_run_goes_on_without_repeating_finished_searches(
    tmp_path: Path,
) -> None:
    """After a limit the same run goes on without repeating finished searches."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS, fail_on_call=2))
    search = FakeSearch(ANSWERS)

    code, _ = run_set(folder, search)

    assert code == 0
    assert len(search.job_calls()) == 1  # only the third job was left
    assert sorted(search.careers_calls()) == ["Beta careers", "Gamma careers"]
    assert read_table(folder / "chain_results.csv")[1]["solved_by"] == SOLVED_BY_CAREERS


def test_a_limit_in_the_careers_search_stops_there_and_goes_on_later(tmp_path: Path) -> None:
    """A limit in the careers search stops there and goes on later."""
    folder = folder_with_rows(tmp_path)

    code, _ = run_set(folder, FakeSearch(ANSWERS, fail_on_call=4))

    assert code == 1
    assert (folder / "page_results.csv").exists()  # the job search and page check finished
    assert (folder / "careers_search.partial.jsonl").exists()
    search = FakeSearch(ANSWERS)
    code, _ = run_set(folder, search)
    assert code == 0
    assert search.job_calls() == []
    assert search.careers_calls() == ["Gamma careers"]


LEVER_ANSWERS = {
    "Python": [hit(ACME_PAGE, "Python Developer - Acme")],
    "Data": [hit("https://jobs.lever.co/beta/2", "Data Engineer - Beta")],
    "Cook": [hit("https://jobs.lever.co/gamma/3", "Cook - Gamma")],
}


def test_a_429_from_one_page_does_not_stop_the_page_check(tmp_path: Path) -> None:
    """A 429 from one page does not stop the page check."""
    folder = folder_with_rows(tmp_path)
    pages = PAGES | {"https://jobs.lever.co/beta/2": (429, "slow down")}

    code, _ = run_set(
        folder,
        FakeSearch(LEVER_ANSWERS),
        pages
        | {"https://jobs.lever.co/gamma/3": job_page(title="Cook", city="Wien", company="Gamma")},
    )

    assert code == 0
    pages_table = {row["id"]: row["verdict"] for row in read_table(folder / "page_results.csv")}
    assert pages_table["an002"] == "rate limited"
    assert pages_table["an001"].startswith("VERIFIED")
    assert pages_table["an003"].startswith("VERIFIED")  # the page after the 429 was still checked


def test_a_site_that_answered_429_twice_is_not_asked_for_its_other_pages(tmp_path: Path) -> None:
    """A site that answered 429 twice is not asked for its other pages."""
    folder = folder_with_rows(tmp_path)
    limited = {
        url: (429, "slow")
        for url in (ACME_PAGE, "https://jobs.lever.co/beta/2", "https://jobs.lever.co/gamma/3")
    }

    code, server = run_set(folder, FakeSearch(LEVER_ANSWERS), limited)

    assert code == 0
    asked = [
        url
        for url in server.asked
        if url.startswith("https://jobs.lever.co/")
        and "/robots" not in url
        and "postings" not in url
    ]
    assert len(asked) == 2  # the third page of the same site was not requested
    verdicts = {row["id"]: row["verdict"] for row in read_table(folder / "page_results.csv")}
    assert set(verdicts.values()) == {"rate limited"}


def test_a_429_page_is_not_saved_as_done_so_a_cut_run_asks_it_again(tmp_path: Path) -> None:
    """A 429 page is not saved as done so a cut run asks it again."""
    folder = folder_with_rows(tmp_path)
    pages = PAGES | {"https://jobs.lever.co/beta/2": (429, "slow down")}
    seen: list[str] = []

    def cut(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "gamma" in str(request.url):
            raise RuntimeError("the run is cut")
        return Server(pages)(request)

    client = httpx.Client(transport=httpx.MockTransport(cut), follow_redirects=True)
    prepare_steps = FakeSearch(LEVER_ANSWERS)
    with pytest.raises(RuntimeError):
        run(folder, prepare_steps, client, client, pause=0, guess=False)

    saved = (folder / "page_check.partial.jsonl").read_text(encoding="utf-8")
    assert "an001" in saved
    assert "an002" not in saved


# ---- preparing a data set ------------------------------------------------------------------


def test_the_row_files_are_copied_in(tmp_path: Path) -> None:
    """The row files are copied in."""
    source = tmp_path / "given.csv"
    source.write_text(ROWS, encoding="utf-8")
    folder = tmp_path / "set"

    prepare(folder, source, None)

    assert (folder / "arbeitnow_rows.csv").read_text(encoding="utf-8") == ROWS
    assert len(read_jobs(folder)) == 3


def test_with_no_rows_at_all_arbeitnow_and_linkedin_get_empty_files(tmp_path: Path) -> None:
    """With no rows at all Arbeitnow and LinkedIn get empty files."""
    folder = tmp_path / "set"

    prepare(folder, None, None)

    assert origins(folder) == ["arbeitnow", "linkedin"]
    assert (folder / "linkedin_rows.csv").read_text(encoding="utf-8").strip() == (
        "linkedin_job_id,title,company,city"
    )


def test_a_folder_that_holds_another_sources_rows_gets_no_empty_files(tmp_path: Path) -> None:
    """A folder that holds another source's rows gets no empty files."""
    folder = tmp_path / "set"
    folder.mkdir()
    (folder / "himalayas_rows.csv").write_text(HIMALAYAS_ROWS, encoding="utf-8")

    prepare(folder, None, None)

    assert origins(folder) == ["himalayas"]


def test_a_second_prepare_does_not_change_the_jobs_of_the_first(tmp_path: Path) -> None:
    """A second prepare does not change the jobs of the first."""
    folder = folder_with_rows(tmp_path)
    other = tmp_path / "other.csv"
    other.write_text("linkedin_job_id,title,company,city\nx,T,C,Y\n", encoding="utf-8")

    prepare(folder, other, None)

    assert len(read_jobs(folder)) == 3


# ---- progress ------------------------------------------------------------------------------


def test_progress_remembers_items_in_a_file_and_forgets_on_clear(tmp_path: Path) -> None:
    """Progress remembers items in a file and forgets on clear."""
    progress = Progress(tmp_path / "p.jsonl")
    assert progress.load() == {}

    progress.add("a", [1, 2])
    progress.add("b", {"x": True})

    assert Progress(tmp_path / "p.jsonl").load() == {"a": [1, 2], "b": {"x": True}}
    progress.clear()
    assert progress.load() == {}
    progress.clear()  # clearing nothing is fine


def test_a_half_written_last_line_is_ignored(tmp_path: Path) -> None:
    """A half-written last line is ignored."""
    path = tmp_path / "p.jsonl"
    Progress(path).add("a", 1)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"key": "b", "val')

    assert Progress(path).load() == {"a": 1}


# ---- the answer for each job ---------------------------------------------------------------

JOBS = [Job("1", "arbeitnow", "T1", "C1", "X"), Job("2", "linkedin", "T2", "C2", "Y")]


def test_a_verified_page_solves_the_job_with_its_link_and_apply_methods() -> None:
    """A verified page solves the job with its link and apply methods."""
    page = {
        "origin": "arbeitnow", "id": "1", "verdict": "VERIFIED: right job, live",
        "url": "https://acme.com/job", "apply": "link", "apply_methods": "link+email",
    }  # fmt: skip

    [line, _] = chain_rows(JOBS, [page], [])

    assert line["solved_by"] == SOLVED_BY_SEARCH
    assert (line["final_url"], line["apply_methods"]) == ("https://acme.com/job", "link+email")
    assert line["why_not"] == ""


def test_a_found_job_is_solved_by_the_careers_page() -> None:
    """A found job is solved by the careers page."""
    found = {
        "origin": "linkedin", "id": "2", "outcome": FOUND, "found_url": "https://x.com/j",
        "apply": "form", "apply_methods": "form",
    }  # fmt: skip
    page = {"origin": "linkedin", "id": "2", "verdict": "opens, but not this job"}

    [_, line] = chain_rows(JOBS, [page], [found])

    assert line["solved_by"] == SOLVED_BY_CAREERS
    assert line["final_url"] == "https://x.com/j"
    assert line["job_search"] == "opens, but not this job"


def test_an_unsolved_job_gives_the_reason_of_the_last_step() -> None:
    """An unsolved job gives the reason of the last step."""
    found = {"origin": "arbeitnow", "id": "1", "outcome": NOT_LISTED, "found_url": ""}

    [line, other] = chain_rows(JOBS, [], [found])

    assert (line["solved_by"], line["why_not"]) == ("", NOT_LISTED)
    assert other["why_not"] == NOT_LOOKED_FOR


def test_an_old_table_without_apply_methods_says_not_measured() -> None:
    """An old table without apply methods says not measured."""
    page = {"origin": "arbeitnow", "id": "1", "verdict": "VERIFIED: right job, live"}

    [line, _] = chain_rows(JOBS, [page], [])

    assert line["apply_methods"] == NOT_MEASURED


def test_the_earlier_run_is_rebuilt_from_its_tables(tmp_path: Path) -> None:
    """The earlier run is rebuilt from its tables."""
    folder = folder_with_rows(tmp_path)
    page_results = tmp_path / "page_results.csv"
    write_table(
        page_results,
        [{"origin": "arbeitnow", "id": "an001", "verdict": "VERIFIED: right job, live"}],
    )
    found_results = tmp_path / "found_results.csv"
    write_table(
        found_results,
        [{"origin": "arbeitnow", "id": "an002", "outcome": FOUND, "found_url": "https://x.com/j"}],
    )

    rows = saved_rows(folder, page_results, found_results)

    assert [row["solved_by"] for row in rows] == [SOLVED_BY_SEARCH, SOLVED_BY_CAREERS, ""]
    assert rows[2]["why_not"] == NOT_LOOKED_FOR


# ---- the report ----------------------------------------------------------------------------


def make_rows(search: int, careers: int, unsolved: dict[str, int]) -> list[dict[str, str]]:
    """Made-up chain lines: how many solved by each step, and how many unsolved for each reason."""
    base = {"company": "", "title": "", "final_url": "", "job_search": "", "apply": ""}
    rows = [
        base
        | {"origin": "arbeitnow", "id": f"s{n}", "solved_by": SOLVED_BY_SEARCH}
        | {"why_not": "", "apply_methods": "link+email"}
        for n in range(search)
    ]
    rows += [
        base
        | {"origin": "linkedin", "id": f"c{n}", "solved_by": SOLVED_BY_CAREERS}
        | {"why_not": "", "apply_methods": "form"}
        for n in range(careers)
    ]
    for reason, count in unsolved.items():
        rows += [
            base
            | {"origin": "arbeitnow", "id": f"{reason}{n}", "solved_by": ""}
            | {"why_not": reason, "apply_methods": ""}
            for n in range(count)
        ]
    return rows


def test_the_report_puts_each_data_set_in_its_own_column_with_its_own_numbers() -> None:
    """The report puts each data set in its own column with its own numbers."""
    text = report(
        {
            "old": make_rows(6, 2, {NO_START: 2}),
            "new": make_rows(3, 1, {NOT_LISTED: 4}),
        }
    )

    lines = {line.split("  ")[0].strip(): line for line in text.splitlines()}
    assert text.splitlines()[0].split() == ["old", "new"]
    assert lines["jobs"].split()[-2:] == ["10", "8"]
    assert lines["TOTAL verified"].split()[-4:] == ["8", "(80%)", "4", "(50%)"]
    assert "solved by the job search + page check" in text


def test_the_report_counts_reasons_and_ways_to_apply() -> None:
    """The report counts reasons and ways to apply."""
    text = report({"old": make_rows(6, 2, {NO_START: 2, NOT_LISTED: 1})})

    rows = {line.strip().rsplit(None, 1)[0]: line.split()[-1] for line in text.splitlines()[1:]}
    assert rows[NO_START] == "2"
    assert rows[NOT_LISTED] == "1"
    assert rows["link"] == "6"
    assert rows["email"] == "6"
    assert rows["form"] == "2"
    assert rows["none"] == "0"


def test_a_data_set_with_no_jobs_does_not_break_the_report() -> None:
    """A data set with no jobs does not break the report."""
    assert "0" in report({"empty": []})


def test_the_report_of_the_folder_lists_saved_then_old_then_new(tmp_path: Path) -> None:
    """The report of the folder lists saved then old then new."""
    for name, search in (("new", 2), ("zzz", 1), ("saved", 3), ("old", 4)):
        folder = tmp_path / name
        folder.mkdir()
        write_table(folder / "chain_results.csv", make_rows(search, 0, {}), CHAIN_FIELDS)

    assert chain_report(tmp_path).splitlines()[0].split() == ["saved", "old", "new", "zzz"]


def test_the_report_of_an_empty_folder_says_nothing_has_finished(tmp_path: Path) -> None:
    """The report of an empty folder says nothing has finished."""
    assert chain_report(tmp_path) == "no data set has finished yet"


def test_tables_round_trip_through_write_table(tmp_path: Path) -> None:
    """Tables round trip through write table."""
    path = tmp_path / "t.csv"

    write_table(path, [{"a": "1, 2", "b": ""}, {"a": "x", "c": "3"}])

    with path.open(newline="", encoding="utf-8") as handle:
        assert list(csv.reader(handle))[0] == ["a", "b", "c"]
    assert read_table(path)[0]["a"] == "1, 2"
    assert results_path(tmp_path, "arbeitnow").name == "arbeitnow_results.csv"


@pytest.mark.parametrize("origin", ["arbeitnow", "linkedin"])
def test_the_row_files_of_both_origins_are_read(tmp_path: Path, origin: str) -> None:
    """The row files of both origins are read."""
    folder = tmp_path / "set"
    folder.mkdir()
    (folder / f"{origin}_rows.csv").write_text(
        "linkedin_job_id,title,company,city\nx,T,C,Y\n", encoding="utf-8"
    )
    prepare(folder, None, None)

    assert [(job.origin, job.id) for job in read_jobs(folder)] == [(origin, "x")]


# ---- everything in one command -------------------------------------------------------------

ENGLISH = (
    "<p>We are looking for an experienced engineer to join our team and build reliable software "
    "for our customers. You will work with a friendly team and write clean, tested code.</p>"
)
GERMAN = (
    "<p>Wir suchen einen erfahrenen Entwickler für unser Team, der gemeinsam mit unseren Kunden "
    "zuverlässige Software entwickelt. Wir bieten ein flexibles Arbeitsumfeld und viele "
    "Vorteile.</p>"
)
NEW_POSTING = {
    "title": "Rust Engineer", "company_name": "Delta", "location": "Kiel", "slug": "r",
    "description": ENGLISH,
}  # fmt: skip
OLD_POSTING = {
    "title": "Python Developer", "company_name": "Acme", "location": "Hamburg",
    "description": ENGLISH,
}  # fmt: skip
NEW_PAGE = "https://jobs.lever.co/delta/1"
ALL_ANSWERS = ANSWERS | {"Rust Engineer": [hit(NEW_PAGE, "Rust Engineer - Delta")]}
ALL_PAGES = PAGES | {
    f"{API_URL}?page=1": json.dumps({"data": [OLD_POSTING, NEW_POSTING]}),
    NEW_PAGE: job_page(title="Rust Engineer", city="Kiel", company="Delta"),
}


def earlier_run(tmp_path: Path) -> Inputs:
    """The files of an earlier run: three old jobs, and the tables its steps left."""
    folder = tmp_path / "earlier"
    folder.mkdir()
    arbeitnow = folder / "arbeitnow_rows.csv"
    arbeitnow.write_text(ROWS, encoding="utf-8")
    linkedin = folder / "linkedin_rows.csv"
    linkedin.write_text("linkedin_job_id,title,company,city\n111,Old LI Job,OldCo,Wien\n", "utf-8")
    page_results = folder / "page_results.csv"
    write_table(
        page_results, [{"origin": "arbeitnow", "id": "an001", "verdict": "VERIFIED: right job"}]
    )
    found_results = folder / "found_results.csv"
    write_table(found_results, [{"origin": "arbeitnow", "id": "an002", "outcome": NOT_LISTED}])
    return Inputs(arbeitnow, linkedin, page_results, found_results)


def everything(
    tmp_path: Path,
    search: FakeSearch | None,
    *,
    inputs: Inputs | None = None,
    pages: dict[str, Any] | None = None,
    **options: Any,
) -> tuple[int, Server, Path]:
    """Run `run_all` on a fake internet. Returns (exit code, the fake internet, the data folder)."""
    server = Server(ALL_PAGES if pages is None else pages)
    transport = httpx.MockTransport(server)
    clients = (
        httpx.Client(transport=transport),
        httpx.Client(transport=transport, follow_redirects=True),
        httpx.Client(transport=transport),
    )
    chain_dir = tmp_path / "chain"
    code = run_all(
        search,
        clients,
        inputs=inputs or earlier_run(tmp_path),
        chain_dir=chain_dir,
        pause=0,
        **({"guess": False} | options),
    )
    return code, server, chain_dir


def test_all_builds_the_earlier_run_runs_old_and_new_and_prints_them_side_by_side(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """All builds the earlier run runs old and new and prints them side by side."""
    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS))

    assert code == 0
    for name in ("saved", "old", "new"):
        assert (chain_dir / name / "chain_results.csv").exists(), name
    shown = capsys.readouterr().out
    assert shown.split("jobs  ")[0].split()[-3:] == ["saved", "old", "new"]
    assert "TOTAL verified" in shown


def test_the_new_data_holds_only_postings_the_old_data_did_not_have(tmp_path: Path) -> None:
    """The new data holds only postings the old data did not have."""
    _, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS))

    jobs = read_jobs(chain_dir / "new")

    assert [(job.company, job.title) for job in jobs] == [("Delta", "Rust Engineer")]
    assert read_table(chain_dir / "new" / "chain_results.csv")[0]["solved_by"] == SOLVED_BY_SEARCH


def test_the_old_data_is_run_live_not_taken_from_the_tables(tmp_path: Path) -> None:
    """The old data is run live not taken from the tables."""
    search = FakeSearch(ALL_ANSWERS)

    _, _, chain_dir = everything(tmp_path, search)

    old = {row["id"]: row for row in read_table(chain_dir / "old" / "chain_results.csv")}
    assert old["an002"]["solved_by"] == SOLVED_BY_CAREERS  # the saved table said not listed
    assert any("Python Developer" in query for query in search.job_calls())


def test_new_alert_jobs_are_added_and_the_ones_already_in_the_old_data_are_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """New alert jobs are added and the ones already in the old data are not."""
    found = [
        AlertJob("111", "Old LI Job", "OldCo", "Wien"),
        AlertJob("222", "Cook", "Gamma", "Wien"),
    ]

    _, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), alerts=lambda: found)

    jobs = read_jobs(chain_dir / "new")
    assert [(job.origin, job.id) for job in jobs] == [("arbeitnow", "an001"), ("linkedin", "222")]
    assert "1 alert jobs are new (1 were already in the old data)" in capsys.readouterr().out


def test_without_alerts_linkedin_is_left_out_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without alerts LinkedIn is left out and says so."""
    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), alerts=None)

    assert code == 0
    assert [job.origin for job in read_jobs(chain_dir / "new")] == ["arbeitnow"]
    assert "LinkedIn is left out of the new data (--skip-alerts)" in capsys.readouterr().out


def test_without_mailbox_settings_the_message_names_the_variables(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without mailbox settings the message names the variables."""
    code, _, _ = everything(tmp_path, FakeSearch(ALL_ANSWERS), alerts=lambda: None)

    assert code == 0
    assert "EMAIL" in capsys.readouterr().out


def test_a_mailbox_that_cannot_be_read_leaves_linkedin_out_and_the_rest_runs(
    tmp_path: Path,
) -> None:
    """A mailbox that cannot be read leaves LinkedIn out and the rest runs."""

    def broken() -> list[AlertJob]:
        raise MailboxError("no route")

    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), alerts=broken)

    assert code == 0
    assert (chain_dir / "new" / "chain_results.csv").exists()


def test_without_earlier_jobs_only_the_new_data_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without earlier jobs only the new data runs."""
    nothing = Inputs(tmp_path / "no.csv", tmp_path / "no2.csv", tmp_path / "no3", tmp_path / "no4")

    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), inputs=nothing)

    assert code == 0
    assert sorted(path.name for path in chain_dir.iterdir()) == ["new"]
    shown = capsys.readouterr().out
    assert "No earlier jobs found" in shown
    assert [job.company for job in read_jobs(chain_dir / "new")] == ["Acme", "Delta"]


def test_a_trial_uses_its_own_folders_and_takes_only_the_first_jobs_of_each_source(
    tmp_path: Path,
) -> None:
    """A trial uses its own folders and takes only the first jobs of each source."""
    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), limit=1)

    assert code == 0
    assert sorted(path.name for path in chain_dir.iterdir()) == ["new-trial", "old-trial"]
    assert len(read_table(chain_dir / "old-trial" / "chain_results.csv")) == 2  # 1 + 1 per source


def test_a_trial_never_counts_as_a_finished_data_set_for_the_real_run(tmp_path: Path) -> None:
    """A trial never counts as a finished data set for the real run."""
    inputs = earlier_run(tmp_path)
    everything(tmp_path, FakeSearch(ALL_ANSWERS), inputs=inputs, limit=1)
    search = FakeSearch(ALL_ANSWERS)

    code, _, chain_dir = everything(tmp_path, search, inputs=inputs)

    assert code == 0
    assert len(read_table(chain_dir / "old" / "chain_results.csv")) == 4  # all four old jobs
    assert search.queries  # the real run did its own searches


def test_running_all_again_does_not_fetch_the_new_postings_again(tmp_path: Path) -> None:
    """Running all again does not fetch the new postings again."""
    inputs = earlier_run(tmp_path)
    everything(tmp_path, FakeSearch(ALL_ANSWERS), inputs=inputs)
    search = FakeSearch(ALL_ANSWERS)

    code, server, _ = everything(tmp_path, search, inputs=inputs)

    assert code == 0
    assert search.queries == []
    assert not any(url.startswith(API_URL) for url in server.asked)


def test_if_arbeitnow_does_not_answer_the_new_data_does_not_run(tmp_path: Path) -> None:
    """If Arbeitnow does not answer the new data does not run."""
    pages = ALL_PAGES | {f"{API_URL}?page=1": (500, "down")}

    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), pages=pages)

    assert code == 1
    assert (chain_dir / "old" / "chain_results.csv").exists()
    assert not (chain_dir / "new" / "chain_results.csv").exists()


def test_a_limit_in_the_old_run_stops_everything_and_prints_no_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A limit in the old run stops everything and prints no report."""
    code, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS, fail_on_call=2))

    assert code == 1
    assert not (chain_dir / "new").exists()
    assert "TOTAL verified" not in capsys.readouterr().out


def test_the_first_jobs_of_each_source_are_taken_with_a_limit(tmp_path: Path) -> None:
    """The first jobs of each source are taken with a limit."""
    inputs = earlier_run(tmp_path)
    folder = tmp_path / "set"
    prepare(folder, inputs.arbeitnow_rows, inputs.linkedin_rows)

    assert len(read_jobs(folder)) == 4
    assert [(j.origin, j.id) for j in read_jobs(folder, 1)] == [
        ("arbeitnow", "an001"),
        ("linkedin", "111"),
    ]


def test_the_inputs_say_whether_there_are_old_jobs_and_old_tables(tmp_path: Path) -> None:
    """The inputs say whether there are old jobs and old tables."""
    inputs = earlier_run(tmp_path)
    nothing = Inputs(tmp_path / "a", tmp_path / "b", tmp_path / "c", tmp_path / "d")

    assert inputs.have_jobs() and inputs.have_tables()
    assert not nothing.have_jobs() and not nothing.have_tables()


def test_running_all_again_keeps_the_alert_jobs_of_the_first_run(tmp_path: Path) -> None:
    """Running all again keeps the alert jobs of the first run."""
    inputs = earlier_run(tmp_path)
    calls: list[int] = []

    def alerts() -> list[AlertJob]:
        calls.append(1)
        return [AlertJob(str(200 + len(calls)), "Cook", "Gamma", "Wien")]

    everything(tmp_path, FakeSearch(ALL_ANSWERS), inputs=inputs, alerts=alerts)
    _, _, chain_dir = everything(tmp_path, FakeSearch(ALL_ANSWERS), inputs=inputs, alerts=alerts)

    assert calls == [1]  # the mailbox was read once
    assert [job.id for job in read_jobs(chain_dir / "new") if job.origin == "linkedin"] == ["201"]


# ---- any source ----------------------------------------------------------------------------

HIMALAYAS_ROWS = (
    "linkedin_job_id,title,company,city\n"
    'hi001,Python Developer,Acme,"Spain, Chile"\n'
    "hi002,Data Engineer,Beta,Remote\n"
)


def himalayas_folder(tmp_path: Path, *, with_arbeitnow: bool = False) -> Path:
    """A data set folder with Himalayas rows put in directly, and Arbeitnow rows if asked."""
    folder = tmp_path / "remote"
    folder.mkdir()
    (folder / "himalayas_rows.csv").write_text(HIMALAYAS_ROWS, encoding="utf-8")
    if with_arbeitnow:
        (folder / "arbeitnow_rows.csv").write_text(ROWS, encoding="utf-8")
    return folder


def test_the_sources_are_the_rows_files_of_the_folder_arbeitnow_and_linkedin_first(
    tmp_path: Path,
) -> None:
    """The sources are the rows files of the folder Arbeitnow and LinkedIn first."""
    for name in ("zeta_rows.csv", "himalayas_rows.csv", "linkedin_rows.csv", "arbeitnow_rows.csv"):
        (tmp_path / name).write_text(HIMALAYAS_ROWS, encoding="utf-8")
    (tmp_path / "page_results.csv").write_text("x", encoding="utf-8")
    (tmp_path / "himalayas_results.csv").write_text("x", encoding="utf-8")

    assert origins(tmp_path) == ["arbeitnow", "linkedin", "himalayas", "zeta"]


def test_a_folder_with_only_himalayas_rows_goes_through_every_step(tmp_path: Path) -> None:
    """A folder with only Himalayas rows goes through every step."""
    folder = himalayas_folder(tmp_path)

    code, _ = run_set(folder, FakeSearch(ANSWERS))

    assert code == 0
    assert (folder / "himalayas_results.csv").exists()
    assert not (folder / "arbeitnow_results.csv").exists()
    lines = {row["id"]: row for row in read_table(folder / "chain_results.csv")}
    assert {row["origin"] for row in lines.values()} == {"himalayas"}
    assert lines["hi001"]["solved_by"] == SOLVED_BY_SEARCH
    assert lines["hi002"]["solved_by"] == SOLVED_BY_CAREERS


def test_the_same_id_in_two_sources_is_two_jobs(tmp_path: Path) -> None:
    """The same id in two sources is two jobs."""
    folder = himalayas_folder(tmp_path)
    (folder / "arbeitnow_rows.csv").write_text(
        "linkedin_job_id,title,company,city\nhi001,Cook,Gamma,Wien\n", encoding="utf-8"
    )

    run_set(folder, FakeSearch(ANSWERS))

    lines = read_table(folder / "chain_results.csv")
    assert sorted((row["origin"], row["id"]) for row in lines) == [
        ("arbeitnow", "hi001"),
        ("himalayas", "hi001"),
        ("himalayas", "hi002"),
    ]


def test_the_report_has_a_line_for_each_source_and_none_for_a_source_no_data_set_has(
    tmp_path: Path,
) -> None:
    """The report has a line for each source and none for a source no data set has."""
    folder = himalayas_folder(tmp_path, with_arbeitnow=True)
    run_set(folder, FakeSearch(ANSWERS))

    shown = report({"remote": read_table(folder / "chain_results.csv")})

    assert "   arbeitnow" in shown and "   himalayas" in shown
    assert "   linkedin" not in shown
    assert shown.index("   arbeitnow") < shown.index("   himalayas")


def test_a_trial_takes_the_first_jobs_of_every_source(tmp_path: Path) -> None:
    """A trial takes the first jobs of every source."""
    folder = himalayas_folder(tmp_path, with_arbeitnow=True)

    jobs = read_jobs(folder, 1)

    assert [(job.origin, job.id) for job in jobs] == [
        ("arbeitnow", "an001"),
        ("himalayas", "hi001"),
    ]


# ---- Himalayas in the one command ----------------------------------------------------------

ELIXIR_PAGE = "https://jobs.lever.co/epsilon/1"


def himalayas_job(title: str, company: str) -> dict[str, Any]:
    """A Himalayas job as the API gives it."""
    return {
        "title": title,
        "companyName": company,
        "locationRestrictions": ["Spain"],
        "parentCategories": ["Developer"],
        "description": ENGLISH,
    }


HIMALAYAS_ANSWER = json.dumps(
    {
        "jobs": [
            himalayas_job("Python Developer", "Acme"),  # already in the old data
            himalayas_job("Elixir Engineer", "Epsilon"),
            himalayas_job("Zig Engineer", "Zeta"),
        ],
        "nextCursor": None,
    }
)
WITH_HIMALAYAS = ALL_PAGES | {
    f"{HIMALAYAS_URL}?limit=20": HIMALAYAS_ANSWER,
    ELIXIR_PAGE: job_page(title="Elixir Engineer", city="Spain", company="Epsilon"),
}
WITH_HIMALAYAS_ANSWERS = ALL_ANSWERS | {
    "Elixir Engineer": [hit(ELIXIR_PAGE, "Elixir Engineer - Epsilon")]
}


def himalayas_rows_of(chain_dir: Path) -> list[dict[str, str]]:
    """The Himalayas rows of the new data set."""
    return read_table(chain_dir / "new" / "himalayas_rows.csv")


def test_all_adds_himalayas_jobs_to_the_new_data_but_not_the_ones_the_old_data_has(
    tmp_path: Path,
) -> None:
    """All adds Himalayas jobs to the new data but not the ones the old data has."""
    _, _, chain_dir = everything(tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=WITH_HIMALAYAS)

    assert [row["title"] for row in himalayas_rows_of(chain_dir)] == [
        "Elixir Engineer",
        "Zig Engineer",
    ]
    lines = {(r["origin"], r["id"]): r for r in read_table(chain_dir / "new" / "chain_results.csv")}
    assert lines[("himalayas", "hi001")]["solved_by"] == SOLVED_BY_SEARCH


def test_himalayas_gets_a_line_in_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Himalayas gets a line in the report."""
    everything(tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=WITH_HIMALAYAS)

    assert "   himalayas" in capsys.readouterr().out


def test_with_skip_himalayas_nothing_is_asked_of_himalayas(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With skip himalayas nothing is asked of Himalayas."""
    _, server, chain_dir = everything(
        tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=WITH_HIMALAYAS, himalayas=False
    )

    assert not any(url.startswith(HIMALAYAS_URL) for url in server.asked)
    assert not (chain_dir / "new" / "himalayas_rows.csv").exists()
    assert "Himalayas is left out of the new data (--skip-himalayas)" in capsys.readouterr().out


def test_if_himalayas_does_not_answer_it_is_left_out_and_the_rest_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """If Himalayas does not answer it is left out and the rest runs."""
    pages = WITH_HIMALAYAS | {f"{HIMALAYAS_URL}?limit=20": (500, "down")}

    code, _, chain_dir = everything(tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=pages)

    assert code == 0
    assert not (chain_dir / "new" / "himalayas_rows.csv").exists()
    assert (chain_dir / "new" / "chain_results.csv").exists()
    assert "Himalayas is left out of the new data: it did not answer" in capsys.readouterr().out


def test_running_all_again_does_not_fetch_himalayas_again_or_say_it_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Running all again does not fetch Himalayas again or say it failed."""
    inputs = earlier_run(tmp_path)
    everything(tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), inputs=inputs, pages=WITH_HIMALAYAS)
    capsys.readouterr()

    _, server, _ = everything(
        tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), inputs=inputs, pages=WITH_HIMALAYAS
    )

    assert not any(url.startswith(HIMALAYAS_URL) for url in server.asked)
    assert "Himalayas is left out" not in capsys.readouterr().out


def test_himalayas_is_fetched_on_a_second_run_even_when_the_alert_rows_already_exist(
    tmp_path: Path,
) -> None:
    """Himalayas is fetched on a second run even when the alert rows already exist."""
    inputs = earlier_run(tmp_path)
    alerts = lambda: [AlertJob("222", "Cook", "Gamma", "Wien")]  # noqa: E731
    answers = WITH_HIMALAYAS_ANSWERS
    everything(
        tmp_path, FakeSearch(answers), inputs=inputs, pages=WITH_HIMALAYAS, alerts=alerts,
        himalayas=False,
    )  # fmt: skip

    _, _, chain_dir = everything(
        tmp_path, FakeSearch(answers), inputs=inputs, pages=WITH_HIMALAYAS, alerts=alerts
    )

    assert [row["title"] for row in himalayas_rows_of(chain_dir)] == [
        "Elixir Engineer",
        "Zig Engineer",
    ]


def test_a_trial_takes_only_as_many_himalayas_jobs_as_its_limit(tmp_path: Path) -> None:
    """A trial takes only as many Himalayas jobs as its limit."""
    _, _, chain_dir = everything(
        tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=WITH_HIMALAYAS, limit=1
    )

    rows = read_table(chain_dir / "new-trial" / "himalayas_rows.csv")
    assert [row["title"] for row in rows] == ["Elixir Engineer"]


# ---- the kind of page ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "company", "kind"),
    [
        ("https://jobs.workable.com/view/abc/cyber-intern-at-proarch", "ProArch", "job site"),
        ("https://www.arbeitnow.com/jobs/companies/acme/dev-1", "Acme", "job site"),
        ("https://www.linkedin.com/jobs/view/1", "Acme", "job site"),
        ("https://himalayas.app/companies/acme/jobs/dev", "Acme", "job site"),
        ("https://jobs.lever.co/acme/1", "Acme", "hiring system"),
        ("https://apply.workable.com/acme/j/1", "Acme", "hiring system"),
        ("https://join.com/companies/acme/1-dev", "Acme", "hiring system"),
        ("https://careers.acme.com/jobs/1", "Acme GmbH", "company site"),
        ("https://www.acme.de/karriere/dev", "Acme", "company site"),
        ("https://unknown.example.org/jobs/1", "Acme", "other site"),
        ("https://notarbeitnow.com/jobs/1", "Acme", "other site"),
    ],
)
def test_a_page_is_told_apart_by_its_address(url: str, company: str, kind: str) -> None:
    """A page is told apart by its address."""
    assert page_kind(url, company) == kind


def test_a_verified_line_has_the_kind_of_its_page_and_an_unsolved_one_has_none() -> None:
    """A verified line has the kind of its page and an unsolved one has none."""
    jobs = [
        Job("a1", "arbeitnow", "Dev", "Acme", "Berlin"),
        Job("a2", "arbeitnow", "Ops", "Beta", "Bonn"),
    ]
    pages = [
        {
            "origin": "arbeitnow",
            "id": "a1",
            "verdict": "VERIFIED: right job, live",
            "url": "https://jobs.workable.com/view/x/dev-at-acme",
        }
    ]

    lines = chain_rows(jobs, pages, [])

    assert [(line["id"], line["page_kind"]) for line in lines] == [("a1", "job site"), ("a2", "")]
    assert "page_kind" in CHAIN_FIELDS


def kind_counts(text: str) -> dict[str, str]:
    """The lines of the report under `kind of page`, label to the last column."""
    lines = text.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith("kind of page"))
    end = next(n for n, line in enumerate(lines) if line.startswith("ways to apply"))
    return {line.strip().rsplit(None, 1)[0]: line.split()[-1] for line in lines[start + 1 : end]}


def test_the_report_counts_the_kinds_of_page_of_the_verified_jobs_only() -> None:
    """The report counts the kinds of page of the verified jobs only."""
    rows = make_rows(3, 1, {NO_START: 2})
    urls = ["https://jobs.lever.co/acme/1", "https://jobs.workable.com/view/x", "", ""]
    for row, url in zip([r for r in rows if r["solved_by"]], urls, strict=False):
        row["final_url"] = url or "https://careers.acme.com/1"
        row["company"] = "Acme"
    rows[2]["page_kind"] = "other site"  # a stored kind is used, not worked out again

    text = report({"old": rows})

    counts = kind_counts(text)
    assert counts["hiring system"] == "1"
    assert counts["job site"] == "1"
    assert counts["company site"] == "1"
    assert counts["other site"] == "1"
    assert counts[NOT_MEASURED] == "0"
    assert "kind of page, on the verified jobs:" in text
    assert len(PAGE_KINDS) == 4


def test_a_verified_line_with_no_link_is_not_measured_in_the_kinds() -> None:
    """A verified line with no link is not measured in the kinds."""
    rows = make_rows(2, 0, {})  # made-up lines have no link and no stored kind

    counts = kind_counts(report({"saved": rows}))

    assert counts[NOT_MEASURED] == "2"
    assert counts["other site"] == "0"


def test_a_page_skipped_for_its_sites_429s_is_not_saved_as_done_either(tmp_path: Path) -> None:
    """A page skipped for its site's 429s is not saved as done either."""
    rows = ROWS + "an004,Rust Engineer,Delta,Kiel\n"
    folder = folder_with_rows(tmp_path, rows)
    answers = LEVER_ANSWERS | {"Rust": [hit("https://delta.test/jobs/4", "Rust Engineer - Delta")]}
    lever = (
        "https://jobs.lever.co/acme/1",
        "https://jobs.lever.co/beta/2",
        "https://jobs.lever.co/gamma/3",
    )
    server = Server({url: (429, "slow") for url in lever})

    def cut(request: httpx.Request) -> httpx.Response:
        if "delta.test" in str(request.url) and not str(request.url).endswith("robots.txt"):
            raise RuntimeError("the run is cut")
        return server(request)

    client = httpx.Client(transport=httpx.MockTransport(cut), follow_redirects=True)
    with pytest.raises(RuntimeError):
        run(folder, FakeSearch(answers), client, client, pause=0)

    partial = folder / "page_check.partial.jsonl"
    saved = partial.read_text(encoding="utf-8") if partial.exists() else ""
    assert "an001" not in saved and "an002" not in saved and "an003" not in saved


def test_all_leaves_out_postings_and_jobs_the_language_gate_would_drop(tmp_path: Path) -> None:
    """All leaves out postings and jobs the language gate would drop."""
    german = {
        "title": "Entwickler", "company_name": "Firma", "location": "Kiel", "slug": "g",
        "description": GERMAN,
    }  # fmt: skip
    spanish = himalayas_job("Consultor SAP", "Pontual") | {"description": GERMAN}
    pages = WITH_HIMALAYAS | {
        f"{API_URL}?page=1": json.dumps({"data": [OLD_POSTING, NEW_POSTING, german]}),
        f"{HIMALAYAS_URL}?limit=20": json.dumps(
            {"jobs": [spanish, himalayas_job("Elixir Engineer", "Epsilon")]}
        ),
    }

    _, _, chain_dir = everything(tmp_path, FakeSearch(WITH_HIMALAYAS_ANSWERS), pages=pages)

    new_titles = {job.title for job in read_jobs(chain_dir / "new")}
    assert "Entwickler" not in new_titles and "Consultor SAP" not in new_titles
    assert {"Rust Engineer", "Elixir Engineer"} <= new_titles


# ---- the board hop -------------------------------------------------------------------------

BOARD = "https://www.arbeitnow.com/jobs/companies/acme/python-dev-1"
HOP_ROWS = (
    "linkedin_job_id,title,company,city,board_url\n"
    f"an001,Python Developer,Acme,Hamburg,{BOARD}\n"
    "an002,Data Engineer,Beta,Berlin,\n"
)
TAGGED = ACME_PAGE + "?utm_source=arbeitnow.com&ref=arbeitnow.com"


def hop_pages(**more: Any) -> dict[str, Any]:
    """The fake internet where Acme's Apply button leads to its Lever page."""
    return PAGES | {BOARD + "/apply": (302, "", {"location": TAGGED})} | more


def test_a_job_the_board_sends_to_a_live_company_page_is_solved_without_any_search(
    tmp_path: Path,
) -> None:
    """A job the board sends to a live company page is solved without any search."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    search = FakeSearch(ANSWERS)

    code, _ = run_set(folder, search, hop_pages())

    assert code == 0
    line = {row["id"]: row for row in read_table(folder / "chain_results.csv")}["an001"]
    assert line["solved_by"] == SOLVED_BY_HOP
    assert line["final_url"] == ACME_PAGE  # the board's tags are gone
    assert (line["hop"], line["job_search"]) == ("found", "not needed: board hop")
    assert line["apply_methods"] not in ("", NOT_MEASURED)  # the page's ways to apply are kept
    assert not [q for q in search.queries if "Python Developer" in q or "Acme" in q]


def test_a_job_without_a_board_address_is_not_hopped_and_goes_on_to_the_search(
    tmp_path: Path,
) -> None:
    """A job without a board address is not hopped and goes on to the search."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    search = FakeSearch({"Data Engineer": [hit(BETA_PAGE, "Data Engineer - Beta")]})

    _, server = run_set(folder, search, hop_pages())

    lines = {row["id"]: row for row in read_table(folder / "chain_results.csv")}
    assert lines["an002"]["hop"] == ""
    assert lines["an002"]["solved_by"] == SOLVED_BY_SEARCH
    assert [u for u in server.asked if u.endswith("/apply")] == [BOARD + "/apply"]


def test_a_company_page_that_does_not_verify_leaves_the_job_to_the_search(tmp_path: Path) -> None:
    """A company page that does not verify leaves the job to the search."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    wrong = {ACME_PAGE: job_page(title="Cook", company="Other Co")}
    search = FakeSearch({"Python Developer": [hit("https://jobs.lever.co/acme/2")]})

    run_set(folder, search, hop_pages(**wrong))

    line = {row["id"]: row for row in read_table(folder / "chain_results.csv")}["an001"]
    assert line["hop"] == "found"  # the board gave a link ...
    assert line["solved_by"] != SOLVED_BY_HOP  # ... but its page was not the job
    assert [q for q in search.queries if "Python Developer" in q]  # so it was searched


def test_a_board_that_does_not_redirect_leaves_the_job_to_the_search(tmp_path: Path) -> None:
    """A board that does not redirect leaves the job to the search."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    search = FakeSearch(ANSWERS)

    run_set(folder, search, PAGES)  # the Apply address is a 404

    lines = {row["id"]: row for row in read_table(folder / "chain_results.csv")}
    assert lines["an001"]["hop"] == "no redirect"
    assert lines["an001"]["solved_by"] == SOLVED_BY_SEARCH


def test_after_two_429s_the_board_is_not_asked_again_and_the_jobs_go_to_the_search(
    tmp_path: Path,
) -> None:
    """After two 429s the board is not asked again and the jobs go to the search."""
    rows = "linkedin_job_id,title,company,city,board_url\n" + "".join(
        f"an00{n},Dev {n},Co{n},X,https://www.arbeitnow.com/jobs/companies/co{n}/dev-{n}\n"
        for n in range(1, 5)
    )
    folder = folder_with_rows(tmp_path, rows)
    pages = {
        f"https://www.arbeitnow.com/jobs/companies/co{n}/dev-{n}/apply": (429, "")
        for n in range(1, 5)
    }

    _, server = run_set(folder, FakeSearch({}), pages)

    assert len([u for u in server.asked if u.endswith("/apply")]) == 2
    lines = read_table(folder / "chain_results.csv")
    assert [row["hop"] for row in lines] == ["rate limited (429)"] * 4  # the last two not asked


def test_a_board_whose_robots_txt_disallows_the_apply_address_is_never_asked(
    tmp_path: Path,
) -> None:
    """A board whose robots.txt disallows the apply address is never asked."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    robots = {"https://www.arbeitnow.com/robots.txt": "User-agent: *\nDisallow: /jobs/"}

    _, server = run_set(folder, FakeSearch(ANSWERS), hop_pages(**robots))

    assert not [u for u in server.asked if u.endswith("/apply")]
    line = {row["id"]: row for row in read_table(folder / "chain_results.csv")}["an001"]
    assert line["hop"] == "robots.txt disallows"


def test_running_again_does_not_hop_again_and_redo_does(tmp_path: Path) -> None:
    """Running again does not hop again and redo does."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    run_set(folder, FakeSearch(ANSWERS), hop_pages())

    _, again = run_set(folder, FakeSearch(ANSWERS), hop_pages())
    assert not [u for u in again.asked if u.endswith("/apply")]

    page_client, fetch_client, redone = clients(hop_pages())
    run(folder, FakeSearch(ANSWERS), page_client, fetch_client, redo=True, pause=0)
    assert [u for u in redone.asked if u.endswith("/apply")] == [BOARD + "/apply"]


def test_the_search_steps_never_look_for_a_job_the_hop_solved(tmp_path: Path) -> None:
    """The search steps never look for a job the hop solved."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    search = FakeSearch(ANSWERS)

    run_set(folder, search, hop_pages())

    assert "Acme careers" not in search.careers_calls()
    assert search.careers_calls() == [] or all("Acme" not in q for q in search.careers_calls())
    assert "an001" not in (folder / "arbeitnow_results.csv").read_text(encoding="utf-8")


def test_the_report_counts_the_hop_asked_the_links_it_gave_and_what_it_solved(
    tmp_path: Path,
) -> None:
    """The report counts the hop asked the links it gave and what it solved."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    run_set(folder, FakeSearch(ANSWERS), hop_pages())

    text = report({"new": read_table(folder / "chain_results.csv")})

    values = {
        line.split("  ")[0].strip(): line.split()[-1] for line in text.splitlines() if "  " in line
    }
    assert values["board hop: asked"] == "1"
    assert values["board hop: gave a link"] == "1"
    [solved_line] = [x for x in text.splitlines() if x.startswith("solved by the board hop")]
    assert solved_line.endswith("1 (50%)")


def test_chain_rows_prefers_a_verified_hop_and_ignores_a_failed_one() -> None:
    """Chain rows prefers a verified hop and ignores a failed one."""
    jobs = [Job("a1", "arbeitnow", "T", "Acme", "X"), Job("a2", "arbeitnow", "T2", "Beta", "Y")]
    hops = [
        {
            "origin": "arbeitnow",
            "id": "a1",
            "hop_reason": "found",
            "verdict": "VERIFIED: x",
            "url": "https://u/1",
        },
        {
            "origin": "arbeitnow",
            "id": "a2",
            "hop_reason": "no redirect",
            "verdict": "no link: no redirect",
            "url": "",
        },
    ]

    lines = chain_rows(jobs, [], [], hops)

    assert (lines[0]["solved_by"], lines[0]["final_url"]) == (SOLVED_BY_HOP, "https://u/1")
    assert (lines[1]["solved_by"], lines[1]["hop"]) == ("", "no redirect")


def test_a_board_whose_robots_txt_cannot_be_read_is_not_asked(tmp_path: Path) -> None:
    """A board whose robots.txt cannot be read is not asked."""
    folder = folder_with_rows(tmp_path, HOP_ROWS)
    robots = {"https://www.arbeitnow.com/robots.txt": (503, "down")}

    _, server = run_set(folder, FakeSearch(ANSWERS), hop_pages(**robots))

    assert not [u for u in server.asked if u.endswith("/apply")]
    line = {row["id"]: row for row in read_table(folder / "chain_results.csv")}["an001"]
    assert line["hop"] == "robots.txt unreadable"


def test_a_data_set_with_no_board_addresses_has_no_hop_step(tmp_path: Path) -> None:
    """A data set with no board addresses has no hop step."""
    folder = folder_with_rows(tmp_path)

    run_set(folder, FakeSearch(ANSWERS))

    assert not (folder / "hop_results.csv").exists()
    assert {row["hop"] for row in read_table(folder / "chain_results.csv")} == {""}


# ---- the company name guess ----------------------------------------------------------------


def test_a_job_whose_company_has_a_board_under_its_name_is_solved_without_the_search(
    tmp_path: Path,
) -> None:
    """A job whose company has a board under its name is solved without the search."""
    folder = folder_with_rows(tmp_path)
    search = FakeSearch(ANSWERS)

    run_set(folder, search, guess=True)

    lines = {row["id"]: row for row in read_table(folder / "chain_results.csv")}
    assert lines["an002"]["solved_by"] == SOLVED_BY_GUESS
    assert lines["an002"]["guess"] == "lever:beta"
    assert lines["an002"]["job_search"] == "not needed: company name guess"
    assert lines["an001"]["guess"] == "no board"
    assert not [q for q in search.queries if "Data Engineer" in q or "Beta" in q]


def test_the_name_guess_can_be_left_out(tmp_path: Path) -> None:
    """The name guess can be left out."""
    folder = folder_with_rows(tmp_path)

    run_set(folder, FakeSearch(ANSWERS), guess=False)

    assert not (folder / "guess_results.csv").exists()
    assert {row["guess"] for row in read_table(folder / "chain_results.csv")} == {""}


def test_on_a_data_set_that_ran_before_only_the_jobs_nothing_solved_are_guessed(
    tmp_path: Path,
) -> None:
    """On a data set that ran before only the jobs nothing solved are guessed."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS), guess=False)
    before = {row["id"]: row["solved_by"] for row in read_table(folder / "chain_results.csv")}
    page_client, fetch_client, server = clients(PAGES)

    run(folder, FakeSearch(ANSWERS), page_client, fetch_client, pause=0)

    tried = {row["id"] for row in read_table(folder / "guess_results.csv")}
    assert tried == {job for job, solved in before.items() if not solved}
    after = {row["id"]: row["solved_by"] for row in read_table(folder / "chain_results.csv")}
    assert {job: by for job, by in after.items() if before[job]} == {
        j: b for j, b in before.items() if b
    }
    assert not [u for u in server.asked if "acme" in u]  # Acme was solved: not guessed


def test_redo_also_forgets_the_name_guess(tmp_path: Path) -> None:
    """Redo also forgets the name guess."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS), guess=True)
    page_client, fetch_client, server = clients(PAGES)

    run(folder, FakeSearch(ANSWERS), page_client, fetch_client, redo=True, pause=0)

    assert [u for u in server.asked if u == BETA_FEED]  # Beta's board was guessed again


def test_the_report_counts_the_jobs_guessed_the_boards_found_and_the_jobs_solved(
    tmp_path: Path,
) -> None:
    """The report counts the jobs guessed the boards found and the jobs solved."""
    folder = folder_with_rows(tmp_path)
    run_set(folder, FakeSearch(ANSWERS), guess=True)

    text = report({"new": read_table(folder / "chain_results.csv")})

    lines = {
        line.split("  ")[0].strip(): line.split()[-1] for line in text.splitlines() if "  " in line
    }
    assert lines["name guess: jobs tried"] == "3"
    assert lines["name guess: board found"] == "1"
    [solved_line] = [x for x in text.splitlines() if x.startswith("solved by the name guess")]
    assert solved_line.endswith("1 (33%)")


def test_chain_rows_looks_at_the_steps_in_the_order_they_run() -> None:
    """Chain rows looks at the steps in the order they run."""
    job = Job("a1", "arbeitnow", "T", "Acme", "X")
    hop = {
        "origin": "arbeitnow",
        "id": "a1",
        "hop_reason": "found",
        "verdict": "VERIFIED: x",
        "url": "https://hop/1",
    }
    guess = {
        "origin": "arbeitnow",
        "id": "a1",
        "outcome": FOUND,
        "found_url": "https://guess/1",
        "guess": "lever:acme",
    }
    page = {"origin": "arbeitnow", "id": "a1", "verdict": "VERIFIED: x", "url": "https://page/1"}
    match = {"origin": "arbeitnow", "id": "a1", "outcome": FOUND, "found_url": "https://careers/1"}

    def solved(*, hops=None, guesses=None, pages=None, matches=None) -> tuple[str, str]:  # type: ignore[no-untyped-def]
        [line] = chain_rows([job], pages or [], matches or [], hops, guesses)
        return line["solved_by"], line["final_url"]

    assert solved(hops=[hop], guesses=[guess], pages=[page], matches=[match]) == (
        SOLVED_BY_HOP,
        "https://hop/1",
    )
    assert solved(guesses=[guess], pages=[page], matches=[match]) == (
        SOLVED_BY_GUESS,
        "https://guess/1",
    )
    assert solved(pages=[page], matches=[match]) == (SOLVED_BY_SEARCH, "https://page/1")
    assert solved(matches=[match]) == (SOLVED_BY_CAREERS, "https://careers/1")


# ---- the page check shared by the hop and the page step ------------------------------------


def test_check_page_does_not_ask_a_site_that_refused_twice_and_says_so() -> None:
    """Check page does not ask a site that refused twice and says so."""
    page_client, _, server = clients({"https://x.test/job": (429, "slow")})
    robots = Robots(page_client, HostPacer(0))
    limits = SiteLimits()
    job = {
        "id": "1",
        "origin": "o",
        "title": "T",
        "company": "C",
        "city": "X",
        "url": "https://x.test/job",
    }

    first, asked_first = check_page(page_client, robots, job, limits)
    second, _ = check_page(page_client, robots, job, limits)
    third, asked_third = check_page(page_client, robots, job, limits)

    assert (first["verdict"], asked_first) == ("rate limited", True)
    assert second["verdict"] == "rate limited"
    assert (third["verdict"], asked_third) == ("rate limited", False)
    assert len([u for u in server.asked if u == "https://x.test/job"]) == 2


# ---- jobs verified by the hiring system's record -------------------------------------------


def test_a_job_saved_by_the_record_is_marked_in_the_table_and_counted_in_the_report() -> None:
    """A job saved by the record is marked in the table and counted in the report."""
    job = Job("a1", "arbeitnow", "T", "Acme", "X")
    other = Job("a2", "arbeitnow", "T2", "Acme", "X")
    base = {
        "origin": "arbeitnow",
        "found_url": "https://c/1",
        "outcome": FOUND,
        "apply_methods": "",
    }
    found = [
        base | {"id": "a1", "note": f"{RECORD_NOTE} (page: nothing readable)"},
        base | {"id": "a2", "note": ""},
    ]

    lines = {line["id"]: line for line in chain_rows([job, other], [], found)}

    assert (lines["a1"]["by_record"], lines["a2"]["by_record"]) == ("yes", "")
    assert lines["a1"]["apply_methods"] == NOT_MEASURED  # a record says nothing about applying
    text = report({"x": list(lines.values())})
    [count] = [x for x in text.splitlines() if "verified by the job record" in x]
    assert count.split()[-1] == "1"
