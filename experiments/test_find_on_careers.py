"""Tests for find_on_careers.py, on made-up pages and a fake HTTP server. No network.

Run with: uv run pytest experiments
"""

import csv
from pathlib import Path

from find_on_careers import pick_start, read_search_results, summary, unsolved_jobs

from job_scout.apply_link.careers import FOUND, NO_START, Job, Start, result_row

# ---- which jobs and which start ------------------------------------------------------------


def result(kind: str, url: str) -> dict[str, str]:
    """One line of the careers search's table."""
    return {"kind": kind, "url": url}


def test_the_start_is_a_board_before_an_own_page_before_a_site() -> None:
    """The start is a board before an own page before a site."""
    results = [
        result("other", "https://glassdoor.de/x"),
        result("own site", "https://acme.com"),
        result("own careers page", "https://acme.com/careers"),
        result("board", "https://jobs.lever.co/acme"),
    ]

    assert pick_start(results) == Start("https://jobs.lever.co/acme", "board")
    assert pick_start(results[:3]) == Start("https://acme.com/careers", "own careers page")
    assert pick_start(results[:2]) == Start("https://acme.com", "own site")


def test_with_only_other_results_there_is_no_start() -> None:
    """With only other results there is no start."""
    assert pick_start([result("other", "https://glassdoor.de/x"), result("ats other", "u")]) is None
    assert pick_start([]) is None


def write_rows(path: Path, rows: list[tuple[str, str, str, str]]) -> Path:
    """Write a made-up table of jobs: id, title, company, city."""
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["linkedin_job_id", "title", "company", "city"])
        writer.writerows(rows)
    return path


def test_only_the_jobs_that_were_not_verified_are_looked_for(tmp_path: Path) -> None:
    """Only the jobs that were not verified are looked for."""
    arbeitnow = write_rows(
        tmp_path / "arbeitnow_rows.csv", [("a1", "T1", "C1", "X"), ("a2", "T2", "C2", "Y")]
    )
    linkedin = write_rows(tmp_path / "linkedin_rows.csv", [("a1", "T3", "C3", "Z")])

    jobs = unsolved_jobs([arbeitnow, linkedin], {("arbeitnow", "a1")})

    # The same id from the other source is a different job.
    assert [(j.origin, j.id, j.title) for j in jobs] == [
        ("arbeitnow", "a2", "T2"),
        ("linkedin", "a1", "T3"),
    ]


def test_a_job_keeps_the_board_address_of_its_rows_and_an_old_file_has_none(
    tmp_path: Path,
) -> None:
    """A job keeps the board address of its rows and an old file has none."""
    new = tmp_path / "arbeitnow_rows.csv"
    new.write_text(
        "linkedin_job_id,title,company,city,board_url\n"
        "a1,T1,C1,X, https://www.arbeitnow.com/jobs/companies/c1/t1 \n"
        "a2,T2,C2,Y,\n",
        encoding="utf-8",
    )
    old = write_rows(tmp_path / "linkedin_rows.csv", [("l1", "T3", "C3", "Z")])

    jobs = unsolved_jobs([new, old], set())

    assert [j.board_url for j in jobs] == ["https://www.arbeitnow.com/jobs/companies/c1/t1", "", ""]


def test_the_search_table_is_read_by_company_in_rank_order(tmp_path: Path) -> None:
    """The search table is read by company in rank order."""
    path = tmp_path / "careers_results.csv"
    path.write_text(
        "company_no,rank,kind,domain,title,url,site_key\n"
        "2,2,other,d,t,u2,k\n2,1,board,d,t,u1,k\n1,1,own site,d,t,u0,k\n",
        encoding="utf-8",
    )

    read = read_search_results(path)

    assert [row["url"] for row in read[2]] == ["u1", "u2"]
    assert [row["url"] for row in read[1]] == ["u0"]


# ---- the summary ---------------------------------------------------------------------------


def test_the_summary_counts_outcomes_and_the_new_total() -> None:
    """The summary counts outcomes and the new total."""
    job = Job("1", "arbeitnow", "Python Developer", "Acme", "Hamburg")
    board = Start("https://jobs.lever.co/acme", "board")
    rows = [
        result_row(job, FOUND, board, route="lever feed"),
        result_row(Job("2", "linkedin", "T", "X", "Y"), NO_START, None),
    ]

    text = summary(rows, verified_before=65, total_jobs=139)

    assert "jobs not verified before: 2" in text
    assert f"1  {FOUND}" in text
    assert f"1  {NO_START}" in text
    assert "lever feed" in text
    assert "verified jobs: 65 of 139 before, 66 of 139 with this step" in text


def test_the_source_of_a_job_is_the_name_of_its_rows_file(tmp_path: Path) -> None:
    """The source of a job is the name of its rows file."""
    himalayas = write_rows(tmp_path / "himalayas_rows.csv", [("hi1", "T1", "C1", "Remote")])
    other = write_rows(tmp_path / "alerts.csv", [("x1", "T2", "C2", "Wien")])

    jobs = unsolved_jobs([himalayas, other], set())

    assert [(j.origin, j.id) for j in jobs] == [("himalayas", "hi1"), ("linkedin", "x1")]
