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
from find_on_careers import FOUND, NO_START, NOT_LISTED, Job
from fresh_arbeitnow_rows import API_URL
from run_chain import (
    CHAIN_FIELDS,
    NOT_LOOKED_FOR,
    NOT_MEASURED,
    SOLVED_BY_CAREERS,
    SOLVED_BY_SEARCH,
    Inputs,
    Progress,
    chain_report,
    chain_rows,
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
from search_alerts import Hit, SearchResult
from test_find_on_careers import Server, job_page, lever_list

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


def run_set(folder: Path, search: FakeSearch | None, pages: dict[str, Any] | None = None) -> tuple:
    """Run the chain with no waiting. Returns (exit code, the fake internet)."""
    page_client, fetch_client, server = clients(PAGES if pages is None else pages)
    code = run(folder, search, page_client, fetch_client, pause=0)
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
        "arbeitnow_results.csv", "linkedin_results.csv", "page_results.csv",
        "careers_results.csv", "found_results.csv", "chain_results.csv",
    ):  # fmt: skip
        assert (folder / name).exists(), name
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

    code = run(folder, search, page_client, fetch_client, redo=True, pause=0)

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


def test_two_429_from_the_pages_stop_the_page_check(tmp_path: Path) -> None:
    """Two 429 from the pages stop the page check."""
    folder = folder_with_rows(tmp_path)
    answers = {
        "Python": [hit(ACME_PAGE, "Python Developer - Acme")],
        "Data": [hit("https://jobs.lever.co/beta/2", "Data Engineer - Beta")],
        "Cook": [hit("https://jobs.lever.co/gamma/3", "Cook - Gamma")],
    }
    pages = {url: (429, "slow down") for url in (ACME_PAGE, "https://jobs.lever.co/beta/2")}

    code, _ = run_set(folder, FakeSearch(answers), pages)

    assert code == 1
    assert not (folder / "page_results.csv").exists()
    assert (folder / "page_check.partial.jsonl").exists()


# ---- preparing a data set ------------------------------------------------------------------


def test_the_row_files_are_copied_in_and_a_missing_origin_gets_an_empty_file(
    tmp_path: Path,
) -> None:
    """The row files are copied in and a missing origin gets an empty file."""
    source = tmp_path / "given.csv"
    source.write_text(ROWS, encoding="utf-8")
    folder = tmp_path / "set"

    prepare(folder, source, None)

    assert (folder / "arbeitnow_rows.csv").read_text(encoding="utf-8") == ROWS
    assert (folder / "linkedin_rows.csv").read_text(encoding="utf-8").strip() == (
        "linkedin_job_id,title,company,city"
    )
    assert len(read_jobs(folder)) == 3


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

NEW_POSTING = {"title": "Rust Engineer", "company_name": "Delta", "location": "Kiel", "slug": "r"}
OLD_POSTING = {"title": "Python Developer", "company_name": "Acme", "location": "Hamburg"}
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
        **options,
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
