"""Tests for run_finder.py: a made-up data set and a fake internet. No network."""

import csv
from pathlib import Path

import httpx
from fakes import Server, job_page
from run_finder import compare, result_rows, run, summary

from job_scout.apply_link.careers import Job
from job_scout.apply_link.finder import HOP, Found, key_of

POSTING = "https://www.arbeitnow.com/jobs/companies/acme/python-developer-1"
LINK = "https://jobs.example.com/p/1"


def write_rows(folder: Path) -> None:
    """A data set of two Arbeitnow jobs: one the board hop solves, one nothing finds."""
    folder.mkdir(parents=True)
    (folder / "arbeitnow_rows.csv").write_text(
        "linkedin_job_id,title,company,city,board_url\n"
        f"an001,Python Developer,Acme GmbH,Hamburg,{POSTING}\n"
        "an002,Cook,Beta,Berlin,\n",
        encoding="utf-8",
    )
    (folder / "linkedin_rows.csv").write_text(
        "linkedin_job_id,title,company,city\n", encoding="utf-8"
    )


def client() -> httpx.Client:
    """A client on a fake internet where only the first job can be found."""
    pages = {POSTING + "/apply": (302, "", {"location": LINK}), LINK: job_page()}
    return httpx.Client(transport=httpx.MockTransport(Server(pages)))


def test_a_line_per_job_says_the_step_the_link_and_what_each_step_saw() -> None:
    """A line per job says the step, the link and what each step saw."""
    jobs = [Job("1", "arbeitnow", "Cook", "Beta", "Berlin")]
    answers = {key_of(jobs[0]): Found(LINK, HOP, {HOP: "found", "job search": "none"})}

    [row] = result_rows(jobs, answers)

    assert row["solved_by"] == HOP
    assert row["final_url"] == LINK
    assert row["trail"] == "board hop: found; job search: none"


def test_a_job_with_no_link_has_empty_step_and_link() -> None:
    """A job with no link has empty step and link."""
    job = Job("1", "arbeitnow", "Cook", "Beta", "Berlin")

    [row] = result_rows([job], {key_of(job): Found()})

    assert (row["solved_by"], row["final_url"]) == ("", "")


def test_the_comparison_counts_both_only_the_chain_and_only_the_finder() -> None:
    """The comparison counts both, only the chain and only the finder."""
    chain = [
        {"origin": "a", "id": "1", "solved_by": "x"},
        {"origin": "a", "id": "2", "solved_by": "x"},
        {"origin": "a", "id": "3", "solved_by": ""},
        {"origin": "a", "id": "4", "solved_by": ""},
        {"origin": "a", "id": "9", "solved_by": "x"},  # not in the finder's table
    ]
    now = [
        {"origin": "a", "id": "1", "solved_by": "y"},
        {"origin": "a", "id": "2", "solved_by": ""},
        {"origin": "a", "id": "3", "solved_by": "y"},
        {"origin": "a", "id": "4", "solved_by": ""},
    ]

    text = compare(now, chain)

    assert "4 jobs in both" in text
    assert "both found 1, only the chain 1, only the finder 1" in text


def test_the_summary_counts_steps_and_sources() -> None:
    """The summary counts steps and sources."""
    rows = [
        {"origin": "arbeitnow", "solved_by": HOP},
        {"origin": "arbeitnow", "solved_by": ""},
        {"origin": "linkedin", "solved_by": "job search"},
        {"origin": "linkedin", "solved_by": HOP},
    ]

    text = summary(rows, 12.0)

    assert "3 of 4 jobs have a link (75%) in 12 s" in text
    assert "2  board hop" in text
    assert "1  no link" in text
    assert "arbeitnow: 1 of 2" in text
    assert "linkedin: 2 of 2" in text


def test_a_run_writes_the_table_and_compares_with_the_chain(tmp_path: Path, capsys) -> None:
    """A run writes the table and compares with the chain."""
    folder = tmp_path / "set"
    write_rows(folder)
    (folder / "chain_results.csv").write_text(
        "origin,id,solved_by\narbeitnow,an001,board hop\narbeitnow,an002,\n", encoding="utf-8"
    )

    rows = run(folder, None, client(), guess=False, workers=2, pause=0)

    with (folder / "finder_results.csv").open(newline="", encoding="utf-8") as handle:
        written = list(csv.DictReader(handle))
    assert written == rows
    assert {row["id"]: row["solved_by"] for row in rows} == {"an001": HOP, "an002": ""}
    out = capsys.readouterr().out
    assert "1 of 2 jobs have a link (50%)" in out
    assert "both found 1, only the chain 0, only the finder 0" in out


def test_a_run_without_a_chain_table_does_not_compare(tmp_path: Path, capsys) -> None:
    """A run without a chain table does not compare."""
    write_rows(tmp_path / "set")

    run(tmp_path / "set", None, client(), guess=False, pause=0)

    assert "Against the chain" not in capsys.readouterr().out
