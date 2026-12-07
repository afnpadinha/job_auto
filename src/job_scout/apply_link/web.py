"""The polite way to ask a website for a page: what every request of the apply-link search obeys.

Public addresses only, `robots.txt` read first (once per site), a pause between two requests to
the same host, a site that answered 429 twice left alone, and a cap on the requests spent on one
company. Redirects are followed by hand so each hop is checked again. Workers may share one
`Fetcher`: the pause, the 429 counts, the robots cache and the caps are all safe to use from
several threads, and a pause is per host, so different sites are asked at the same time while one
site never gets more than one request per pause.
"""

import ipaddress
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import httpx

REQUEST_CAP = 6  # requests spent on one company; robots.txt files are not counted
PAUSE_SECONDS = 1.0  # between two requests to the same host
MAX_BYTES = 1_500_000
FEED_MAX_BYTES = 20_000_000  # a big company's whole job list is far larger than a page
MAX_REDIRECTS = 5
MAX_429_PER_SITE = 2
ROBOTS_TOKEN = "job-scout"
RATE_LIMITED = "rate limited (429)"
NOT_A_WEB_ADDRESS = "not a web address"
_REDIRECTS = {301, 302, 303, 307, 308}


def host_of(url: str) -> str:
    """The host of an address, or an empty text if it has none."""
    return urlparse(url).hostname or ""


def is_public(url: str) -> bool:
    """False for anything that is not an http(s) address on the open internet.

    The name is not looked up: a site whose name points at a private address is not caught.
    """
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


class SiteLimits:
    """How often each site answered 429, and so which sites are not to be asked again."""

    def __init__(self, maximum: int = MAX_429_PER_SITE) -> None:
        """Start with no answers counted."""
        self._maximum = maximum
        self._answers: Counter[str] = Counter()
        self._lock = threading.Lock()

    def record(self, host: str) -> None:
        """Count one more 429 from this site."""
        with self._lock:
            self._answers[host] += 1

    def blocked(self, host: str) -> bool:
        """True once the site has answered 429 as often as allowed: more requests are refused."""
        with self._lock:
            return self._answers[host] >= self._maximum


class HostPacer:
    """Spaces the requests to one host, whichever thread makes them.

    A thread reserves its turn under a lock and sleeps outside it, so threads asking different
    hosts never wait for each other, and threads asking the same host go one pause apart.
    """

    def __init__(
        self,
        pause: float = PAUSE_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start with no host asked yet. `sleep` and `clock` are replaced in tests."""
        self._pause = pause
        self._sleep = sleep
        self._clock = clock
        self._next_turn: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        """Return when it is this thread's turn to ask `host`."""
        with self._lock:
            now = self._clock()
            turn = max(now, self._next_turn.get(host, now))
            self._next_turn[host] = turn + self._pause
        if turn > now:
            self._sleep(turn - now)


class Robots:
    """robots.txt of each site, read once. A page is opened only if its site allows it."""

    def __init__(
        self, client: httpx.Client, pacer: HostPacer | None = None, token: str = ROBOTS_TOKEN
    ) -> None:
        """Start empty. `pacer` spaces the reads of robots.txt like any other request."""
        self._client = client
        self._pacer = pacer or HostPacer()
        self._token = token
        self._parsers: dict[str, robotparser.RobotFileParser | None] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def allows(self, url: str) -> bool | None:
        """True or False, or None if the site's robots.txt cannot be read (a 5xx or no answer)."""
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        with self._guard:
            lock = self._locks.setdefault(base, threading.Lock())
        with lock:  # one thread reads a site's robots.txt; the others wait and then use it
            if base not in self._parsers:
                self._pacer.wait(parts.hostname or "")
                self._parsers[base] = self._read(base)
            parser = self._parsers[base]
        return None if parser is None else parser.can_fetch(self._token, url)

    def _read(self, base: str) -> robotparser.RobotFileParser | None:
        parser = robotparser.RobotFileParser()
        try:
            response = self._client.get(base + "/robots.txt", timeout=10)
        except httpx.HTTPError:
            return None
        if response.status_code >= 500:
            return None
        # A missing robots.txt (4xx) means everything is allowed.
        parser.parse(response.text.splitlines() if response.status_code == 200 else [])
        return parser


@dataclass
class Fetched:
    """The answer to one request. An empty `reason` means it worked.

    `status` is the HTTP status of the last answer (0 when nothing was asked or no answer came).
    `location` is only set when a redirect was not followed (`get(..., follow=False)`).
    """

    text: str = ""
    final_url: str = ""
    reason: str = ""
    status: int = 0
    location: str = ""

    @property
    def ok(self) -> bool:
        """Whether the page or list came back."""
        return not self.reason


class Fetcher:
    """Makes the requests: public addresses only, polite, capped per company."""

    def __init__(
        self,
        client: httpx.Client,
        robots: Robots,
        pacer: HostPacer | None = None,
        cap: int = REQUEST_CAP,
        limits: SiteLimits | None = None,
    ) -> None:
        """Start with no requests made. The client must not follow redirects by itself.

        `pacer` and `limits` can be shared with other steps and threads, so a site is paced and
        refused as one, whoever asks.
        """
        self._client = client
        self._robots = robots
        self._pacer = pacer or HostPacer()
        self._cap = cap
        self._used: Counter[str] = Counter()
        self._used_lock = threading.Lock()
        self.limits = limits or SiteLimits()

    def used(self, company: str) -> int:
        """How many requests have been spent on a company."""
        with self._used_lock:
            return self._used[company]

    def get(self, company: str, url: str, *, feed: bool = False, follow: bool = True) -> Fetched:
        """Fetch a page, or a job list when `feed` is true (no robots.txt check for those).

        Counts every request against the company's cap, redirects included. With `follow` false
        the first redirect is not followed: the answer carries its `status` and `location`, for
        a caller that only wants to know where an address leads (a job board's Apply button) and
        still gets robots.txt, the pause, the cap and the 429 count.
        """
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not is_public(current):
                return Fetched(reason="address is not public")
            host = host_of(current)
            if self.limits.blocked(host):
                return Fetched(reason=RATE_LIMITED)  # more requests would only be refused
            if not feed:
                allowed = self._robots.allows(current)
                if allowed is None:
                    return Fetched(reason="robots.txt unreadable")
                if not allowed:
                    return Fetched(reason="robots.txt disallows")
            if not self._spend(company):
                return Fetched(reason="request cap reached")
            self._pacer.wait(host)
            try:
                status, location, body = self._request(
                    current, FEED_MAX_BYTES if feed else MAX_BYTES
                )
            except httpx.InvalidURL:  # an address httpx cannot make a request from
                return Fetched(reason=NOT_A_WEB_ADDRESS)
            except httpx.HTTPError as error:
                return Fetched(reason=f"error: {type(error).__name__}")
            if status in _REDIRECTS and location:
                if not follow:
                    return Fetched(final_url=current, status=status, location=location)
                try:
                    current = urljoin(current, location)
                except ValueError:  # urllib refuses a Location such as `http://[bad`
                    return Fetched(reason=NOT_A_WEB_ADDRESS)
                continue
            if status == 429:
                self.limits.record(host)
                return Fetched(reason=RATE_LIMITED, status=status)
            if status != 200:
                return Fetched(reason=f"HTTP {status}", status=status)
            return Fetched(body.decode("utf-8", errors="replace"), current, status=status)
        return Fetched(reason="too many redirects")

    def _spend(self, company: str) -> bool:
        """Count one request against the company's cap, or say the cap is used up."""
        with self._used_lock:
            if self._used[company] >= self._cap:
                return False
            self._used[company] += 1
            return True

    def _request(self, url: str, limit: int) -> tuple[int, str, bytes]:
        with self._client.stream("GET", url) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > limit:
                    break
            return response.status_code, response.headers.get("location", ""), body
