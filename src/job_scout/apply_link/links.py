"""Where a link points: the sites jobs are copied to, the hiring systems, and what a link names.

Pure functions on addresses, no network. A job board or aggregator holds a copy of a posting; a
hiring system (Greenhouse, Lever, ...) holds a company's own postings; `careers_url_from` and
`site_key` say which company's board or site a link belongs to.
"""

import re
from urllib.parse import urlparse

# Job boards and aggregators: copies of a posting, not the employer's page. Left out of search A.
BOARD_DOMAINS = [
    "linkedin.com", "indeed.com", "glassdoor.com", "stepstone.at", "stepstone.de", "xing.com",
    "karriere.at", "kununu.com", "jooble.org", "adzuna.at", "builtin.com", "studysmarter.de",
    "hvcapital.com", "bankersbrain.ai",
]  # fmt: skip
# Recruiting platforms that host a company's own postings: the only places search B looks.
ATS_DOMAINS = [
    "smartrecruiters.com", "greenhouse.io", "lever.co", "ashbyhq.com", "personio.de",
    "personio.com", "workable.com", "recruitee.com", "join.com", "teamtailor.com",
    "myworkdayjobs.com", "successfactors.com", "successfactors.eu",
]  # fmt: skip


def domain_of(url: str) -> str:
    """The host of a link without a leading `www.`."""
    return (urlparse(url).hostname or "").removeprefix("www.")


def on_domain(domain: str, domains: list[str]) -> bool:
    """True if `domain` is one of `domains` or a subdomain of one of them."""
    # The dot matters: "notlever.co" must not count as "lever.co".
    return any(domain == d or domain.endswith("." + d) for d in domains)


# Words in a link or title that say "this is where the company lists its jobs".
CAREER_WORDS = re.compile(
    r"(?i)career|karriere|\bjobs?\b|stellen|join-us|work-with-us|vacanc|open-positions"
)
# Second-level labels that belong to the country, so the company's name is one label further left.
_COUNTRY_SECOND_LEVELS = {"co", "com", "org", "ac", "gov"}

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


def site_key(url: str) -> str | None:
    """What identifies the company's place on the web: its board on a hiring system, else its site.

    Two links with the same key are the same company's board or the same company's site.
    """
    host = domain_of(url)
    if not host:
        return None
    if on_domain(host, ATS_DOMAINS):
        board = careers_url_from(url)
        return board.lower() if board else None
    labels = host.split(".")
    keep = 3 if len(labels) >= 3 and labels[-2] in _COUNTRY_SECOND_LEVELS else 2
    return ".".join(labels[-keep:])
