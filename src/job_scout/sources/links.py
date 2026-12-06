"""Clean a job's link, so the same job seen with different tracking parameters is one link.

`jobs.apply_url` is unique on its exact text, so `.../jobs/1?utm_source=a` and `.../jobs/1` would
be two jobs. A link is cleaned once, when the posting is read, and the cleaned link is what the
database sees. The original posting stays untouched in `raw`.

Only what is safe to change is changed. A query parameter is removed only when it is a well known
tracking name: removing one that carries the job's id (`?id=7`, `?gh_jid=7`, `?ref=7`) would merge
two different jobs, which is worse than keeping a duplicate (an exact copy of the text is still
caught by the database's same-text rule).
"""

from urllib.parse import urlsplit, urlunsplit

# Whole names. Names that can carry a job reference (`ref`, `source`, `src`) are not here.
TRACKING_NAMES = frozenset(
    {"gh_src", "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "trk", "trkid", "ref_src"}
    | {"jobpipeline"}
)
# Prefixes: `utm_source`, `utm_medium`, ... and Lever's `lever-source`, `lever-origin`.
TRACKING_PREFIXES = ("utm_", "lever-")
_DEFAULT_PORTS = {"http": "80", "https": "443"}


def _is_tracking(pair: str) -> bool:
    name = pair.split("=", 1)[0].lower()
    return name in TRACKING_NAMES or name.startswith(TRACKING_PREFIXES)


def clean_link(url: str | None) -> str | None:
    """Return the link without what does not identify the job, or None if there is no link.

    Cleaned: the scheme and host are lowercased, a default port is dropped, a trailing slash on
    the path is dropped, well known tracking parameters are dropped (the others keep their order
    and spelling), and so is the fragment, except a fragment that is a route (`#/jobs/7`).
    A blank link is None. A text that is not an http(s) address is returned trimmed and otherwise
    as it was.
    """
    if url is None or not url.strip():
        return None
    text = url.strip()
    parts = urlsplit(text)
    if parts.scheme.lower() not in _DEFAULT_PORTS or not parts.netloc:
        return text
    scheme = parts.scheme.lower()
    userinfo, _, host = parts.netloc.rpartition("@")
    host = host.lower().removesuffix(":" + _DEFAULT_PORTS[scheme])
    netloc = f"{userinfo}@{host}" if userinfo else host
    path = parts.path.rstrip("/") if parts.path != "/" else parts.path
    query = "&".join(pair for pair in parts.query.split("&") if pair and not _is_tracking(pair))
    fragment = parts.fragment if parts.fragment.startswith("/") else ""
    return urlunsplit((scheme, netloc, path, query, fragment))
