"""Find the company's own apply link for jobs found on a board: the whole chain, in parallel.

For one company the steps run in this order, and a job leaves the chain as soon as one step has
a page that is verified (right title, right company, still live):
  1. board hop: the job board's Apply button redirects to the company's own link;
  2. name guess: the company's board on a hiring system, under a name made from its name;
  3. job search: the search service, then the best result's page is checked;
  4. careers search: the search service finds the company's careers page, which is crawled.
Steps 3 and 4 need a search function; without one they are skipped and the trail says so.

One company is one unit of work (its request cap and its crawl stay whole), and companies run on
a bounded thread pool. All workers share one polite `Fetcher`: a pause per host, a count of 429
answers per site, robots.txt read once. A worker never changes shared state except through those;
it returns its result, and a worker that crashes is recorded as a job with no link, not lost.
A time budget stops starting new work, so a caller with a deadline gets an answer in time.
"""

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx

from job_scout.apply_link.careers import FOUND, Job, search_company
from job_scout.apply_link.guess import guess_company
from job_scout.apply_link.hop import hop
from job_scout.apply_link.judge import judge, norm
from job_scout.apply_link.search import (
    Searcher,
    SearchResult,
    careers_payload,
    job_payload,
    judge_result,
    start_from,
)
from job_scout.apply_link.web import REQUEST_CAP, Fetcher, HostPacer, Robots, SiteLimits
from job_scout.http import HttpError

logger = logging.getLogger(__name__)

MAX_WORKERS = 8  # companies at once; each host is still asked one request per pause
SEARCH_COOLDOWN = 60.0  # seconds without searching after a 429, then searching is tried again
HOP = "board hop"
GUESS = "name guess"
SEARCH = "job search"
CAREERS = "careers page"
OUT_OF_TIME = "not tried: time budget used up"
NO_KEY = "skipped: no search key"
SEARCH_LIMIT = "skipped: search paused after a 429"

JobKey = tuple[str, str]  # (origin, id) of a job
Trails = dict[JobKey, dict[str, str]]
Solve = Callable[[Job, str, str], None]  # (job, link, step): the job leaves the chain


@dataclass(frozen=True)
class Found:
    """The answer for one job: the company's link and the step that found it, or no link.

    `trail` says, step by step, what happened; it is how a job with no link is explained.
    """

    url: str = ""
    by: str = ""
    trail: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Whether a verified link was found."""
        return bool(self.url)


def key_of(job: Job) -> JobKey:
    """What identifies a job in the finder's answer."""
    return (job.origin, job.id)


class Finder:
    """Runs the chain for companies. Safe to share between threads."""

    def __init__(
        self,
        client: httpx.Client,
        searcher: Searcher | None = None,
        *,
        pacer: HostPacer | None = None,
        limits: SiteLimits | None = None,
        cap: int = REQUEST_CAP,
        guess: bool = True,
        search_cooldown: float = SEARCH_COOLDOWN,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Set up the shared fetcher.

        Args:
            client: Asks for pages and for the job board's Apply button; must not follow
                redirects by itself (the fetcher follows them by hand, and checks each hop).
            searcher: Runs one search of the search service, or None when there is no key.
            pacer: The pause per host; shared with other steps that ask the same sites.
            limits: The 429 count per site; shared likewise.
            cap: Requests a company may use on its careers pages.
            guess: Whether the name guess runs (it spends many requests for few links).
            search_cooldown: Seconds no search is made after the service answers 429. It is a
                pause, not a stop: a per-minute limit clears, and the Finder lives on.
            clock: Replaced in tests.
        """
        self._searcher = searcher
        pacer = pacer or HostPacer()
        self._fetcher = Fetcher(client, Robots(client, pacer), pacer, cap, limits or SiteLimits())
        self._guess = guess
        self._clock = clock
        self._deadline: float | None = None
        self._search_cooldown = search_cooldown
        self._search_resumes_at = 0.0  # the clock time before which no search is made
        self._search_lock = threading.Lock()

    # ---- many companies ----------------------------------------------------------------

    def find_all(
        self,
        jobs: list[Job],
        *,
        workers: int = MAX_WORKERS,
        budget_seconds: float | None = None,
    ) -> dict[JobKey, Found]:
        """Run the chain for every job, one company per worker. One answer per job.

        Args:
            jobs: The jobs to find a link for. Jobs of one company go to one worker.
            workers: How many companies run at once.
            budget_seconds: No new company or step starts after this long; the jobs left are
                answered with no link and a trail saying the time ran out.
        """
        self._deadline = None if budget_seconds is None else self._clock() + budget_seconds
        by_company: dict[str, list[Job]] = defaultdict(list)
        for job in jobs:
            by_company[norm(job.company)].append(job)
        answers: dict[JobKey, Found] = {}
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            started = [
                (group, pool.submit(self.find_company, group)) for group in by_company.values()
            ]
            for group, future in started:
                try:
                    answers |= future.result()
                except Exception as error:
                    logger.exception("finding the link failed for %s", group[0].company)
                    failed = Found(trail={"error": type(error).__name__})
                    answers |= {key_of(job): failed for job in group}
        return answers

    # ---- one company -------------------------------------------------------------------

    def find_company(self, jobs: list[Job]) -> dict[JobKey, Found]:
        """Run the chain for the jobs of one company. One answer per job."""
        company = jobs[0].company
        key = norm(company)
        trails: Trails = {key_of(job): {} for job in jobs}
        answers: dict[JobKey, Found] = {}

        def solve(job: Job, url: str, by: str) -> None:
            answers[key_of(job)] = Found(url, by, trails[key_of(job)])

        def open_jobs() -> list[Job]:
            return [job for job in jobs if key_of(job) not in answers]

        steps: list[Callable[[], None]] = [
            lambda: self._board_hop(key, open_jobs(), trails, solve),
            lambda: self._name_guess(key, company, open_jobs(), trails, solve),
            lambda: self._job_search(key, open_jobs(), trails, solve),
            lambda: self._careers(key, company, open_jobs(), trails, solve),
        ]
        for step in steps:
            if not open_jobs():
                break
            if self._out_of_time():
                for job in open_jobs():
                    trails[key_of(job)].setdefault("time", OUT_OF_TIME)
                break
            step()
        for job in open_jobs():
            answers[key_of(job)] = Found(trail=trails[key_of(job)])
        solved = sum(answer.ok for answer in answers.values())
        logger.info("%s: %d of %d jobs have a link", company, solved, len(jobs))
        return answers

    # ---- the steps ---------------------------------------------------------------------

    def _board_hop(self, key: str, jobs: list[Job], trails: Trails, solve: Solve) -> None:
        for job in jobs:
            if not job.board_url:
                continue
            trail = trails[key_of(job)]
            result = hop(self._fetcher, f"{key}:apply:{job.id}", job.board_url)
            trail[HOP] = result.reason
            if result.link and self._verified(f"{key}:hop:{job.id}", job, result.link, trail, HOP):
                solve(job, result.link, HOP)

    def _name_guess(
        self, key: str, company: str, jobs: list[Job], trails: Trails, solve: Solve
    ) -> None:
        if not self._guess:
            return
        by_key = {key_of(job): job for job in jobs}
        for row in guess_company(self._fetcher, key, company, jobs):
            job = by_key[(row["origin"], row["id"])]
            trails[key_of(job)][GUESS] = row.get("guess") or row["outcome"]
            if row["outcome"] == FOUND:
                solve(job, row["found_url"], GUESS)

    def _job_search(self, key: str, jobs: list[Job], trails: Trails, solve: Solve) -> None:
        for job in jobs:
            trail = trails[key_of(job)]
            if self._out_of_time():
                trail.setdefault("time", OUT_OF_TIME)
                return
            result, why_not = self._search(job_payload(job.title, job.company, job.city))
            if result is None:
                trail[SEARCH] = why_not
                continue
            outcome = judge_result(job.title, job.company, result)
            trail[SEARCH] = outcome.verdict
            if outcome.verdict == "found" and self._verified(
                f"{key}:page:{job.id}", job, outcome.url, trail, SEARCH
            ):
                solve(job, outcome.url, SEARCH)

    def _careers(
        self, key: str, company: str, jobs: list[Job], trails: Trails, solve: Solve
    ) -> None:
        result, why_not = self._search(careers_payload(company))
        if result is None:
            for job in jobs:
                trails[key_of(job)][CAREERS] = why_not
            return
        by_key = {key_of(job): job for job in jobs}
        for row in search_company(self._fetcher, key, start_from(result.hits, company), jobs):
            job = by_key[(row["origin"], row["id"])]
            trails[key_of(job)][CAREERS] = row["outcome"]
            if row["outcome"] == FOUND:
                solve(job, row["found_url"], CAREERS)

    # ---- helpers -----------------------------------------------------------------------

    def _search(self, payload: dict[str, Any]) -> tuple[SearchResult | None, str]:
        """One search, or None and the reason there is none (no key, a limit, a failed call)."""
        if self._searcher is None:
            return None, NO_KEY
        if self._cooling_down():
            return None, SEARCH_LIMIT
        try:
            return self._searcher(payload), ""
        except HttpError as error:
            if error.status == 429:  # more calls would only fail: every worker waits
                self._start_cooldown()
                logger.error("search limit reached (429): %s", error.reason)
                return None, SEARCH_LIMIT
            logger.warning("search failed: %s", error.reason)
            return None, f"search failed: {error.reason}"

    def _verified(self, cap_key: str, job: Job, url: str, trail: dict[str, str], step: str) -> bool:
        """Open the page and say whether it is this job, live. The reason goes to the trail."""
        got = self._fetcher.get(cap_key, url)
        if not got.ok:
            trail[step] = f"page: {got.reason}"
            return False
        wanted = {"title": job.title, "company": job.company, "city": job.city}
        verdict = judge(wanted, got.text, got.final_url)["verdict"]
        trail[step] = f"page: {verdict}"
        return verdict.startswith("VERIFIED")

    def _cooling_down(self) -> bool:
        with self._search_lock:
            return self._clock() < self._search_resumes_at

    def _start_cooldown(self) -> None:
        with self._search_lock:
            self._search_resumes_at = self._clock() + self._search_cooldown

    def _out_of_time(self) -> bool:
        return self._deadline is not None and self._clock() >= self._deadline
