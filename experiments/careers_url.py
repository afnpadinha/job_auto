"""Experiment, step 1 of the careers flow: from a job's link to its company's job-list page.

A search hit is the page of one job. The page that lists all of a company's jobs (the future
`companies.careers_url`) is found from that link alone, with no network call: the domain and the
first folder after it.
    jobs.acme.example/careers/job/123?utm_source=x  ->  jobs.acme.example/careers
    careers.acme.example/job/Data-Engineer/123      ->  careers.acme.example
(`job` and `jobs` are the posting itself, not a careers folder, so they are not kept.)
Recruiting platforms differ, so a small table says how much of their link names the company.
Boards and aggregators give None, and the company's `careers_url` stays empty. The rule comes
from a few real links: it is tested on made-up companies, and a later step fetches the page
before trusting it.
"""

from urllib.parse import urlparse

from search_alerts import BOARD_DOMAINS, on_domain

# Platform domain -> how many path segments identify the company's board.
PLATFORM_PATH_SEGMENTS = {
    "join.com": 2,  # join.com/companies/<company>/<job>
    "greenhouse.io": 1,  # boards.greenhouse.io/<company>/jobs/<id>
    "ashbyhq.com": 1,  # jobs.ashbyhq.com/<company>/<id>
    "lever.co": 1,  # jobs.lever.co/<company>/<id>
    "smartrecruiters.com": 1,  # jobs.smartrecruiters.com/<Company>/<id>
}
WORKABLE_HOST = (
    "apply.workable.com"  # apply.workable.com/<company>/j/<id>; jobs.workable.com is a board
)
RECRUITEE_DOMAIN = "recruitee.com"  # <company>.recruitee.com/o/<job>: the host is the board
POSTING_SEGMENTS = {"job", "jobs"}  # the posting itself, never a careers folder


def _platform_segments(host: str) -> int | None:
    """How many path segments name the company on a known platform, or None if not one."""
    if host == WORKABLE_HOST:
        return 1
    if on_domain(host, [RECRUITEE_DOMAIN]):
        return 0
    return next((n for d, n in PLATFORM_PATH_SEGMENTS.items() if on_domain(host, [d])), None)


def careers_url_from(job_url: str) -> str | None:
    """The job-list page for a job's link, or None if it cannot be told from the link.

    Args:
        job_url: The link of one job, as a search returned it.

    Returns:
        An https link without query, fragment or trailing slash. None for a job board or
        aggregator, for a link that is not http(s), and for a platform link with no company.
    """
    parsed = urlparse(job_url.strip())
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if parsed.scheme not in ("http", "https") or not host:
        return None
    if on_domain(host, BOARD_DOMAINS) or host == "jobs.workable.com":
        return None  # a copy of the posting: its list is the board's, not the company's
    segments = [part for part in parsed.path.split("/") if part]
    needed = _platform_segments(host)
    if needed is None:  # a company's own site: the first folder, unless it is the posting itself
        first = segments[:1]
        board = [] if first and first[0].lower() in POSTING_SEGMENTS else first
    elif len(segments) >= needed:
        board = segments[:needed]
    else:
        return None  # a platform link that does not say which company
    return "https://" + "/".join([host, *board])
