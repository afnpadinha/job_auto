"""Tests for apply_link/finder.py: the whole chain on a fake internet and a fake search service.

No network: pages come from a `Server`, search answers from a function. Concurrency is tested
with barriers, not sleeps.
"""

import threading
from typing import Any

import httpx
import pytest
from fakes import JOB, LEVER, Server, job_page, lever_list

from job_scout.apply_link.careers import Job
from job_scout.apply_link.finder import (
    CAREERS,
    GUESS,
    HOP,
    NO_KEY,
    OUT_OF_TIME,
    SEARCH,
    SEARCH_LIMIT,
    Finder,
    Found,
    key_of,
)
from job_scout.apply_link.search import Hit, SearchResult
from job_scout.apply_link.web import HostPacer
from job_scout.http import HttpError

POSTING = "https://www.arbeitnow.com/jobs/companies/acme/python-developer-1"
COMPANY_LINK = "https://jobs.example.com/p/1"
HOPPING = Job("1", "arbeitnow", "Python Developer (m/f/d)", "Acme GmbH", "Hamburg", POSTING)
APPLY = {POSTING + "/apply": (302, "", {"location": COMPANY_LINK})}


class Search:
    """A fake search service: answers by the kind of search, and remembers every payload."""

    def __init__(self, job: list[Hit] | None = None, careers: list[Hit] | None = None) -> None:
        """`job` answers searches for a job, `careers` searches for a company's careers page."""
        self.job = job or []
        self.careers = careers or []
        self.payloads: list[dict[str, Any]] = []

    def __call__(self, payload: dict[str, Any]) -> SearchResult:
        """Answer one search."""
        self.payloads.append(payload)
        hits = self.careers if payload["query"].endswith(" careers") else self.job
        return SearchResult(hits, tokens=1)


def hit(url: str, title: str) -> Hit:
    """A search result."""
    return Hit(title, url, url.split("/")[2])


def finder_for(
    pages: dict[str, Any],
    searcher: Any = None,
    **options: Any,
) -> tuple[Finder, Server]:
    """A Finder on a fake internet, with no pause and no name guess unless asked."""
    server = Server(pages)
    client = httpx.Client(transport=httpx.MockTransport(server))
    options = {"guess": False, "pacer": HostPacer(0)} | options
    return Finder(client, searcher, **options), server


def never_searched(payload: dict[str, Any]) -> SearchResult:
    """A search service that must not be called."""
    raise AssertionError(f"searched for {payload}")


# ---- the steps, in order -------------------------------------------------------------------


def test_the_board_hop_solves_a_job_and_nothing_else_is_asked() -> None:
    """The board hop solves a job and nothing else is asked."""
    finder, _ = finder_for(APPLY | {COMPANY_LINK: job_page()}, never_searched)

    answers = finder.find_all([HOPPING])

    answer = answers[key_of(HOPPING)]
    assert (answer.url, answer.by) == (COMPANY_LINK, HOP)
    assert answer.trail[HOP].startswith("page: VERIFIED")


def test_a_hop_link_that_does_not_verify_goes_on_to_the_job_search() -> None:
    """A hop link that does not verify goes on to the job search."""
    own = "https://jobs.acme.example/python-developer"
    search = Search(job=[hit(own, "Python Developer (m/f/d) | Acme")])
    pages = APPLY | {COMPANY_LINK: (404, "gone"), own: job_page()}
    finder, _ = finder_for(pages, search)

    [answer] = finder.find_all([HOPPING]).values()

    assert (answer.url, answer.by) == (own, SEARCH)
    assert answer.trail[HOP] == "page: HTTP 404"


def test_a_job_the_search_does_not_find_goes_on_to_the_careers_crawl() -> None:
    """A job the search does not find goes on to the careers crawl."""
    search = Search(careers=[hit("https://jobs.lever.co/acme/9", "Cook")])
    pages = {LEVER: lever_list("Python Developer"), "https://jobs.lever.co/acme/0": job_page()}
    finder, _ = finder_for(pages, search)

    [answer] = finder.find_all([JOB]).values()

    assert (answer.url, answer.by) == ("https://jobs.lever.co/acme/0", CAREERS)
    assert answer.trail[SEARCH] == "none"
    assert len(search.payloads) == 2  # one search for the job, one for the careers page


def test_the_name_guess_finds_a_board_with_no_search_at_all() -> None:
    """The name guess finds a board with no search at all."""
    pages = {LEVER: lever_list("Python Developer"), "https://jobs.lever.co/acme/0": job_page()}
    finder, _ = finder_for(pages, never_searched, guess=True)

    [answer] = finder.find_all([JOB]).values()

    assert (answer.url, answer.by) == ("https://jobs.lever.co/acme/0", GUESS)


def test_the_name_guess_can_be_turned_off() -> None:
    """The name guess can be turned off."""
    pages = {LEVER: lever_list("Python Developer"), "https://jobs.lever.co/acme/0": job_page()}
    finder, server = finder_for(pages, None, guess=False)

    [answer] = finder.find_all([JOB]).values()

    assert not answer.ok
    assert server.asked == []


def test_a_job_with_no_board_address_skips_the_hop() -> None:
    """A job with no board address skips the hop."""
    finder, server = finder_for({}, Search())

    [answer] = finder.find_all([JOB]).values()

    assert HOP not in answer.trail
    assert server.asked == []


def test_a_job_nothing_found_says_what_each_step_saw() -> None:
    """A job nothing found says what each step saw."""
    finder, _ = finder_for(APPLY | {COMPANY_LINK: (404, "gone")}, Search())

    [answer] = finder.find_all([HOPPING]).values()

    assert not answer.ok
    assert answer.trail == {
        HOP: "page: HTTP 404",
        SEARCH: "none",
        CAREERS: "no careers page from the search",
    }


# ---- politeness and limits -----------------------------------------------------------------


def test_the_hop_is_not_asked_when_the_boards_robots_txt_forbids_it() -> None:
    """The hop is not asked when the boards robots txt forbids it."""
    robots = "https://www.arbeitnow.com/robots.txt"
    finder, server = finder_for(APPLY | {robots: "User-agent: *\nDisallow: /jobs/"}, Search())

    [answer] = finder.find_all([HOPPING]).values()

    assert answer.trail[HOP] == "robots.txt disallows"
    assert POSTING + "/apply" not in server.asked


def test_a_board_that_answers_429_is_counted_and_not_asked_again() -> None:
    """A board that answers 429 is counted and not asked again."""
    answers = {POSTING + "/apply": (429, "slow down")}
    second = Job("2", "arbeitnow", "Cook", "Beta", "Berlin", POSTING.replace("acme", "beta") + "-2")
    answers[second.board_url + "/apply"] = (429, "slow down")
    third = Job("3", "arbeitnow", "Chef", "Gamma", "Wien", POSTING.replace("acme", "gamma") + "-3")
    finder, server = finder_for(answers, Search())

    finder.find_all([HOPPING, second, third], workers=1)

    assert third.board_url + "/apply" not in server.asked  # the board had answered 429 twice


def test_the_job_pages_have_their_own_cap_so_the_crawl_keeps_its_whole() -> None:
    """The job pages have their own cap so the crawl keeps its whole."""
    own = "https://jobs.acme.example/python-developer"
    search = Search(
        job=[hit(own, "Python Developer (m/f/d) | Acme")],
        careers=[hit("https://jobs.lever.co/acme/9", "Cook")],
    )
    pages = {
        own: (404, "gone"),
        LEVER: lever_list("Python Developer"),
        "https://jobs.lever.co/acme/0": job_page(),
    }
    finder, _ = finder_for(pages, search, cap=2)  # the crawl needs exactly two: list and page

    [answer] = finder.find_all([JOB]).values()

    assert (answer.url, answer.by) == ("https://jobs.lever.co/acme/0", CAREERS)


def test_a_robots_txt_that_cannot_be_read_is_not_taken_as_permission() -> None:
    """A robots txt that cannot be read is not taken as permission."""
    finder, server = finder_for(
        APPLY | {"https://www.arbeitnow.com/robots.txt": (500, "error")}, Search()
    )

    [answer] = finder.find_all([HOPPING]).values()

    assert answer.trail[HOP] == "robots.txt unreadable"
    assert POSTING + "/apply" not in server.asked


def test_the_hop_page_has_its_own_cap_so_the_crawl_keeps_its_whole() -> None:
    """The hop page has its own cap so the crawl keeps its whole."""
    search = Search(careers=[hit("https://jobs.lever.co/acme/9", "Cook")])
    pages = APPLY | {
        COMPANY_LINK: (404, "gone"),
        LEVER: lever_list("Python Developer (m/f/d)"),
        "https://jobs.lever.co/acme/0": job_page(),
    }
    finder, _ = finder_for(pages, search, cap=2)

    [answer] = finder.find_all([HOPPING]).values()

    assert (answer.url, answer.by) == ("https://jobs.lever.co/acme/0", CAREERS)


# ---- a page that opens but is not the job --------------------------------------------------


def test_a_hop_page_that_is_another_job_is_not_taken() -> None:
    """A hop page that is another job is not taken."""
    finder, _ = finder_for(APPLY | {COMPANY_LINK: job_page(title="Head Chef")}, Search())

    [answer] = finder.find_all([HOPPING]).values()

    assert not answer.ok
    assert answer.trail[HOP].startswith("page: ") and "VERIFIED" not in answer.trail[HOP][:12]


def test_a_search_result_page_that_is_another_job_is_not_taken() -> None:
    """A search result page that is another job is not taken."""
    own = "https://jobs.acme.example/python-developer"
    search = Search(job=[hit(own, "Python Developer (m/f/d) | Acme")])
    finder, _ = finder_for({own: job_page(title="Head Chef")}, search)

    [answer] = finder.find_all([JOB]).values()

    assert not answer.ok
    assert answer.trail[SEARCH].startswith("page: ")


def test_a_result_with_another_title_is_not_even_opened() -> None:
    """A result with another title is not even opened."""
    own = "https://jobs.acme.example/head-chef"
    search = Search(job=[hit(own, "Head Chef | Acme")])
    finder, server = finder_for({own: job_page()}, search)

    [answer] = finder.find_all([JOB]).values()

    assert not answer.ok
    assert own not in server.asked


# ---- no search service ---------------------------------------------------------------------


def test_without_a_search_function_the_search_steps_are_skipped_and_say_so() -> None:
    """Without a search function the search steps are skipped and say so."""
    finder, _ = finder_for({}, None)

    [answer] = finder.find_all([JOB]).values()

    assert not answer.ok
    assert answer.trail[SEARCH] == NO_KEY
    assert answer.trail[CAREERS] == NO_KEY


def test_without_a_search_function_the_hop_still_works() -> None:
    """Without a search function the hop still works."""
    finder, _ = finder_for(APPLY | {COMPANY_LINK: job_page()}, None)

    [answer] = finder.find_all([HOPPING]).values()

    assert answer.by == HOP


def test_a_429_from_the_search_pauses_every_later_search() -> None:
    """A 429 from the search pauses every later search."""
    calls: list[str] = []

    def limited(payload: dict[str, Any]) -> SearchResult:
        calls.append(payload["query"])
        raise HttpError("status", "limit reached", 429)

    jobs = [JOB, Job("2", "arbeitnow", "Cook", "Beta", "Berlin")]
    finder, _ = finder_for({}, limited)

    answers = finder.find_all(jobs, workers=1)

    assert len(calls) == 1
    assert {a.trail[SEARCH] for a in answers.values()} == {SEARCH_LIMIT}


class HandClock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def __call__(self) -> float:
        """The time."""
        return self.now


def test_searching_starts_again_when_the_cooldown_after_a_429_is_over() -> None:
    """Searching starts again when the cooldown after a 429 is over."""
    clock = HandClock()
    answers = [HttpError("status", "slow down", 429), SearchResult([], tokens=0)]
    calls: list[str] = []

    def service(payload: dict[str, Any]) -> SearchResult:
        calls.append(payload["query"])
        answer = answers.pop(0) if answers else SearchResult([], tokens=0)
        if isinstance(answer, HttpError):
            raise answer
        return answer

    finder, _ = finder_for({}, service, clock=clock, search_cooldown=60)
    first, second = JOB, Job("2", "arbeitnow", "Cook", "Beta", "Berlin")

    finder.find_company([first])  # the 429 starts the cooldown
    n_after_429 = len(calls)
    clock.now = 59
    finder.find_company([second])  # still cooling down: not asked
    assert len(calls) == n_after_429
    clock.now = 60
    [answer] = finder.find_company([second]).values()  # over: asked again

    assert len(calls) > n_after_429
    assert answer.trail[SEARCH] == "none"


def test_a_later_429_extends_the_cooldown() -> None:
    """A later 429 extends the cooldown."""
    clock = HandClock()
    finder, _ = finder_for({}, Search(), clock=clock, search_cooldown=60)

    finder._start_cooldown()  # a 429 at time 0: resumes at 60
    clock.now = 30
    finder._start_cooldown()  # another at 30: resumes at 90
    clock.now = 70

    assert finder._cooling_down()
    clock.now = 90
    assert not finder._cooling_down()


def test_429s_from_many_workers_at_once_start_one_cooldown() -> None:
    """429s from many workers at once start one cooldown."""
    at_once = threading.Barrier(4, timeout=3)
    calls: list[str] = []

    def limited(payload: dict[str, Any]) -> SearchResult:
        calls.append(payload["query"])
        at_once.wait()  # all four are inside the search when the first 429 is raised
        raise HttpError("status", "slow down", 429)

    jobs = [Job(str(n), "arbeitnow", "Cook", f"Company{n}", "Berlin") for n in range(4)]
    finder, _ = finder_for({}, limited, search_cooldown=60)

    answers = finder.find_all(jobs, workers=4)

    assert len(calls) == 4  # nobody was told to wait before the 429s came
    assert {a.trail[SEARCH] for a in answers.values()} == {SEARCH_LIMIT}


def test_a_failed_search_goes_on_to_the_next_step() -> None:
    """A failed search goes on to the next step."""

    def broken(payload: dict[str, Any]) -> SearchResult:
        raise HttpError("status", "server error", 500)

    finder, _ = finder_for({}, broken)

    [answer] = finder.find_all([JOB]).values()

    assert answer.trail[SEARCH] == "search failed: server error"
    assert answer.trail[CAREERS] == "search failed: server error"


# ---- companies in parallel -----------------------------------------------------------------


def test_two_companies_are_worked_on_at_the_same_time() -> None:
    """Two companies are worked on at the same time."""
    both_inside = threading.Barrier(2, timeout=3)
    passed: list[str] = []

    def meeting(payload: dict[str, Any]) -> SearchResult:
        both_inside.wait()  # returns only when the other company's worker is here too
        passed.append(payload["query"])
        return SearchResult([], tokens=0)

    jobs = [JOB, Job("2", "arbeitnow", "Cook", "Beta", "Berlin")]
    finder, _ = finder_for({}, meeting)

    finder.find_all(jobs, workers=2)

    assert len(passed) >= 2


def test_the_jobs_of_one_company_are_one_unit_of_work() -> None:
    """The jobs of one company are one unit of work."""
    search = Search()
    jobs = [JOB, Job("2", "arbeitnow", "Data Engineer", "Acme GmbH", "Hamburg")]
    finder, _ = finder_for({}, search)

    finder.find_all(jobs, workers=4)

    queries = [payload["query"] for payload in search.payloads]
    assert sum(query.endswith(" careers") for query in queries) == 1  # the company, once
    assert len(queries) == 3  # one search for each job, one for the company


def test_every_job_gets_an_answer_whatever_happens() -> None:
    """Every job gets an answer whatever happens."""
    jobs = [JOB, Job("2", "arbeitnow", "Cook", "Beta", "Berlin"), HOPPING]
    finder, _ = finder_for({}, Search())

    answers = finder.find_all(jobs)

    assert set(answers) == {key_of(job) for job in jobs}


def test_a_worker_that_crashes_is_recorded_and_the_others_still_answer() -> None:
    """A worker that crashes is recorded and the others still answer."""

    def crashing(payload: dict[str, Any]) -> SearchResult:
        if "Beta" in payload["query"]:
            raise RuntimeError("bug in a search function")
        return SearchResult([], tokens=0)

    beta = Job("2", "arbeitnow", "Cook", "Beta", "Berlin")
    finder, _ = finder_for(APPLY | {COMPANY_LINK: job_page()}, crashing)

    answers = finder.find_all([beta, HOPPING])

    assert answers[key_of(beta)] == Found(trail={"error": "RuntimeError"})
    assert answers[key_of(HOPPING)].by == HOP


# ---- the time budget -----------------------------------------------------------------------


class Clock:
    """A clock that says 0 when the budget starts and `later` after that."""

    def __init__(self, later: float) -> None:
        """Remember what to say after the first look."""
        self._calls = 0
        self._later = later

    def __call__(self) -> float:
        """The time."""
        self._calls += 1
        return 0.0 if self._calls == 1 else self._later


def test_when_the_budget_is_spent_no_step_starts_and_the_trail_says_so() -> None:
    """When the budget is spent no step starts and the trail says so."""
    finder, server = finder_for(
        APPLY | {COMPANY_LINK: job_page()}, never_searched, clock=Clock(100)
    )

    [answer] = finder.find_all([HOPPING], budget_seconds=10).values()

    assert not answer.ok
    assert answer.trail["time"] == OUT_OF_TIME
    assert server.asked == []


def test_inside_the_budget_everything_runs() -> None:
    """Inside the budget everything runs."""
    finder, _ = finder_for(APPLY | {COMPANY_LINK: job_page()}, never_searched, clock=Clock(5))

    [answer] = finder.find_all([HOPPING], budget_seconds=10).values()

    assert answer.by == HOP


def test_a_search_stops_part_way_when_the_budget_runs_out() -> None:
    """A search stops part way when the budget runs out."""
    # looks: deadline set (0), company start (0 -> 1 call), step check, then late
    calls = {"n": 0}

    def clock() -> float:
        calls["n"] += 1
        return 0.0 if calls["n"] <= 4 else 100.0

    searched: list[str] = []

    def search(payload: dict[str, Any]) -> SearchResult:
        searched.append(payload["query"])
        return SearchResult([], tokens=0)

    jobs = [JOB, Job("2", "arbeitnow", "Data Engineer", "Acme GmbH", "Hamburg")]
    finder, _ = finder_for({}, search, clock=clock)

    answers = finder.find_all(jobs, budget_seconds=10)

    assert len(searched) < 4
    assert OUT_OF_TIME in {a.trail.get("time") for a in answers.values()}


@pytest.mark.parametrize("workers", [0, -3])
def test_a_silly_number_of_workers_still_runs_one(workers: int) -> None:
    """A silly number of workers still runs one."""
    finder, _ = finder_for({}, Search())

    assert set(finder.find_all([JOB], workers=workers)) == {key_of(JOB)}
