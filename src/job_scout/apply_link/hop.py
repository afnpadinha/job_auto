"""Ask a job board where its Apply button goes, to get the company's own link.

Arbeitnow's posting page has an Apply button at `<posting address>/apply`. It answers with a
redirect whose `Location` is the company's own page or hiring system (found in 12 of 12 jobs
tried). One request per job, and the redirect is not followed: the company's server is never
asked. The link comes back without the parameters the board added (`utm_source=arbeitnow.com`,
`ref=arbeitnow.com`, `source=Arbeitnow`): any parameter whose value names the board is dropped,
then the pipeline's own `clean_link` runs. A parameter the board did not name (`gh_jid`, JOIN's
`pid`) stays.

Nothing is saved here: `hop` answers for one posting, the finder decides what to do with it.
The request goes through the polite `Fetcher` (robots.txt, the pause, the cap, the 429 count), so
this module only reads what came back.
"""

from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from job_scout.apply_link.web import NOT_A_WEB_ADDRESS, Fetched, Fetcher
from job_scout.sources.links import clean_link

# The API gives posting addresses on Arbeitnow's country sites too (in the first live run: .co.uk
# 49, .fr 25, .com 24, .ch 2 of 100). The Apply button works the same on each.
BOARD_HOSTS = ("arbeitnow.com", "arbeitnow.co.uk", "arbeitnow.fr", "arbeitnow.ch", "arbeitnow.nl")
BOARD_NAME = "arbeitnow"

FOUND = "found"
NOT_ON_BOARD = "not an address on the board"
NO_REDIRECT = "no redirect"
STAYS_ON_BOARD = "goes back to the board"


@dataclass(frozen=True)
class Hop:
    """What the board's Apply button gave: the company's link, or why there is none."""

    link: str | None
    reason: str


def on_board(url: str, hosts: tuple[str, ...] = BOARD_HOSTS) -> bool:
    """True for an https address on one of the board's own hosts (or a subdomain of one)."""
    parts = urlsplit(url.strip())
    name = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(name == h or name.endswith("." + h) for h in hosts)


def without_board_tags(url: str, board: str = BOARD_NAME) -> str | None:
    """The link without the parameters whose value names the board, and otherwise cleaned."""
    parts = urlsplit(url)
    kept = [
        pair
        for pair in parts.query.split("&")
        if board not in unquote(pair.partition("=")[2]).lower()
    ]
    return clean_link(urlunsplit(parts._replace(query="&".join(kept))))


def apply_address(posting_url: str) -> str | None:
    """The address of the posting's Apply button, or None if the posting is not on the board."""
    if not on_board(posting_url):
        return None
    return posting_url.strip().split("?")[0].rstrip("/") + "/apply"


def _why_no_redirect(got: Fetched) -> str:
    """Why the Apply address gave no redirect to read."""
    if got.status and got.status != 429:
        return NO_REDIRECT  # it answered, but not with a redirect
    return got.reason  # not asked (robots.txt, a limit, the cap), a 429, or the request failed


def hop(fetcher: Fetcher, cap_key: str, posting_url: str) -> Hop:
    """Ask `<posting_url>/apply` where it leads, without following the redirect.

    Only an address on the board is asked. The request is one of `cap_key`'s requests.
    Reasons that come from the fetcher are passed on as it words them: `robots.txt disallows`,
    `rate limited (429)`, `error: ConnectTimeout`.
    """
    apply_url = apply_address(posting_url)
    if apply_url is None:
        return Hop(None, NOT_ON_BOARD)
    got = fetcher.get(cap_key, apply_url, follow=False)
    if not got.location:
        return Hop(None, _why_no_redirect(got))
    try:
        target = urljoin(apply_url, got.location)
        if not target.lower().startswith(("http://", "https://")):
            return Hop(None, NOT_A_WEB_ADDRESS)
        if on_board(target):
            return Hop(None, STAYS_ON_BOARD)
        return Hop(without_board_tags(target), FOUND)
    except ValueError:  # urllib refuses an address such as `http://[bad`
        return Hop(None, NOT_A_WEB_ADDRESS)
