"""A fake internet for the apply-link tests: answers by address and remembers every request."""

import json
from typing import Any

import httpx

from job_scout.apply_link.careers import Job
from job_scout.apply_link.web import Fetcher, HostPacer, Robots


class Server:
    """A fake internet: answers by address, and remembers every address asked."""

    def __init__(self, pages: dict[str, Any]) -> None:
        """`pages` maps an address to a body, or to (status, body) or (status, body, headers)."""
        self.pages = pages
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        url = str(request.url)
        self.asked.append(url)
        answer = self.pages.get(url, (404, "not found"))
        if isinstance(answer, str):
            answer = (200, answer)
        status, body, *rest = answer
        headers = rest[0] if rest else {}
        data = body.encode()
        # Sent in pieces, as a real server does, so the size limit has something to cut.
        pieces = (data[start : start + 65_536] for start in range(0, len(data), 65_536))
        return httpx.Response(status, content=pieces, headers=headers)


def fetcher_for(pages: dict[str, Any], cap: int = 6) -> tuple[Fetcher, Server]:
    """A Fetcher that talks to a fake internet, with no waiting."""
    server = Server(pages)
    client = httpx.Client(transport=httpx.MockTransport(server))
    pacer = HostPacer(0)
    return Fetcher(client, Robots(client, pacer), pacer, cap=cap), server


def real_asks(server: Server) -> list[str]:
    """What was asked, without the robots.txt files."""
    return [url for url in server.asked if not url.endswith("/robots.txt")]


# ---- made-up pages and lists --------------------------------------------------------------

JOB = Job("1", "arbeitnow", "Python Developer (m/f/d)", "Acme GmbH", "Hamburg")
FILLER = "We build software for logistics. " * 20


def job_page(title: str = "Python Developer", city: str = "Hamburg", company: str = "Acme") -> str:
    """A made-up job page that the judge will call VERIFIED for JOB."""
    return (
        f"<html><head><title>{title} - {company}</title></head><body><h1>{title}</h1>"
        f"<p>{FILLER} {city}. {company}.</p></body></html>"
    )


def links(*pairs: tuple[str, str]) -> str:
    """A made-up careers page: just the links, as (address, label)."""
    body = "".join(f'<a href="{href}">{label}</a>' for href, label in pairs)
    return f"<html><body>{body}</body></html>"


LEVER = "https://api.lever.co/v0/postings/acme?mode=json"


def lever_list(*titles: str) -> str:
    """A made-up Lever job list; each job's page is https://jobs.lever.co/acme/<n>."""
    return json.dumps(
        [
            {
                "text": t,
                "categories": {"location": "Hamburg"},
                "hostedUrl": f"https://jobs.lever.co/acme/{n}",
            }
            for n, t in enumerate(titles)
        ]
    )


def join_page(number: int, count: int, *jobs: tuple[str, str]) -> str:
    """A made-up JOIN company page: its jobs as (title, path under the company) and its paging."""
    paging = (
        f'{{"pagination":{{"page":{number},"pageCount":{count},"pageSize":5,"total":{count * 5}}}}}'
    )
    body = "".join(f'<a href="/companies/acme/{path}">{title}</a>' for title, path in jobs)
    return f"<html><body>{body}<script>var state = {paging};</script></body></html>"
