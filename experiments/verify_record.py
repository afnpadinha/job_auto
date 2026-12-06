"""Experiment: judge a job from the hiring system's own record of it, not from its web page.

Some company pages cannot be judged: they are drawn by JavaScript (nothing readable), or they show
the job without the company's name (only part matches). Greenhouse and Workable publish each job
as JSON on a public address, with its title, its place and whether it is live, and that does not
depend on how the company shows it:

    Greenhouse  GET boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>
                `title`, `company_name`, `location.name`, `offices`; a closed job answers 404
    Workable    GET apply.workable.com/api/v2/accounts/<board>/jobs/<shortcode>
                `title`, `state` ("published" when live), `location`, `description`, `requirements`;
                it has no company field, so the company's name has to be in the text

`judge_record` is the pure judgment, with the same verdict words as `verify_pages.judge`, so a
verified record counts like a verified page. Only the title, the company and whether the job is live
are checked; it says nothing about how to apply. Nothing goes to the database.
Run the tests with: uv run pytest experiments
"""

import html
import json
from typing import Any

from verify_pages import company_named, norm, title_matches, visible_text

RECORD_NOTE = "verified by the job record"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _words(payload: dict[str, Any], *keys: str) -> str:
    """The plain text of some HTML fields (Greenhouse sends its HTML escaped)."""
    return " ".join(visible_text(html.unescape(_text(payload.get(key)))) for key in keys)


def _greenhouse(payload: dict[str, Any]) -> tuple[str, str, str, bool]:
    """Title, the text that has to name the company, the place, and whether the job is live."""
    location = payload.get("location")
    offices = payload.get("offices")
    names = [_text(location.get("name"))] if isinstance(location, dict) else []
    names += [_text(o.get("name")) for o in offices if isinstance(o, dict)] if offices else []
    # The company's own field only: a description can name any other company. A job that is
    # closed is not on the address at all (404), so an answer is a live job.
    return _text(payload.get("title")), _text(payload.get("company_name")), " ".join(names), True


def _workable(payload: dict[str, Any]) -> tuple[str, str, str, bool]:
    location = payload.get("location")
    place = (
        " ".join(_text(location.get(key)) for key in ("city", "region", "country"))
        if isinstance(location, dict)
        else ""
    )
    named_in = _words(payload, "description", "requirements", "benefits")
    return _text(payload.get("title")), named_in, place, payload.get("state") == "published"


def judge_record(vendor: str, text: str, job: dict[str, str]) -> dict[str, Any]:
    """Judge a job's record (the JSON text) against the job we were looking for. Pure.

    Args:
        vendor: `greenhouse` or `workable`.
        text: The record as the hiring system sent it.
        job: The job as `title`, `company` and `city`.

    Returns:
        The facts (`title_ok`, `company_ok`, `city_ok`, `live`) and a `verdict` in the words of
        `verify_pages.judge`: `VERIFIED: right job, live` when the job is live, its title matches
        and the company is named; otherwise why not.
    """
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    readers = {"greenhouse": _greenhouse, "workable": _workable}
    if not isinstance(payload, dict) or vendor not in readers:
        return {"verdict": "record unreadable"}
    title, named_in, place, live = readers[vendor](payload)
    facts = {
        "title_ok": title_matches(job["title"], [title]),
        "company_ok": company_named(job["company"], norm(named_in)),
        "city_ok": bool(norm(job["city"])) and norm(job["city"]) in norm(place),
        "live": live,
    }
    if not title:
        verdict = "record unreadable"
    elif not live:
        verdict = "closed or not found"
    elif facts["title_ok"] and facts["company_ok"]:
        verdict = "VERIFIED: right job, live"
    elif facts["title_ok"] or facts["company_ok"]:
        verdict = "record: only part matches"
    else:
        verdict = "record: not this job"
    return facts | {"verdict": verdict}
