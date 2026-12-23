"""Turns a link to a job into the board it lives on.

Nobody publishes a directory of company job boards, but the public job lists link to
thousands of postings. Each link names its board, so the lists double as the directory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit


@dataclass(frozen=True, slots=True)
class Link:
    """Where a job link points. `board` is empty when only the job's id can be told."""

    system: str
    board: str
    job_id: str = ""


# `/en-US/Careers/job/…`, but also `/lc/job/…`, where the two letters are the site itself.
_LOCALE = r"(?:[a-z]{2}(?:-[A-Za-z]{2})?/(?!job/|details/))?"
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (system, re.compile(pattern))
    for system, pattern in [
        (
            "greenhouse",
            r"^(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/"
            r"(?!embed/)(?P<board>[\w-]+)(?:/jobs/(?P<id>\d+))?",
        ),
        ("lever", rf"^jobs(?:\.eu)?\.lever\.co/(?P<board>[^/?#]+)(?:/(?P<id>{_UUID}))?"),
        ("ashby", rf"^jobs\.ashbyhq\.com/(?P<board>[^/?#]+)(?:/(?P<id>{_UUID}))?"),
        (
            "smartrecruiters",
            r"^(?:jobs|careers)\.smartrecruiters\.com/(?:oneclick-ui/company/)?"
            r"(?P<board>[\w-]+)(?:/(?P<id>\d+))?",
        ),
        ("workable", r"^apply\.workable\.com/(?!j/)(?P<board>[\w-]+)(?:/j/(?P<id>\w+))?"),
        ("workable", r"^apply\.workable\.com/(?P<board>)j/(?P<id>\w+)"),
    ]
]
_WORKDAY = re.compile(
    rf"^(?P<tenant>[\w-]+)\.(?P<pod>wd\d+)\.myworkdayjobs\.com/{_LOCALE}(?P<site>[^/?#]+)"
    r"(?:/(?:job|details)/(?P<path>[^?#]+))?"
)
_WORKDAY_SHARED = re.compile(
    rf"^(?P<pod>wd\d+)\.myworkdaysite\.com/{_LOCALE}recruiting/(?P<tenant>[\w-]+)/(?P<site>[^/?#]+)"
    r"(?:/(?:job|details)/(?P<path>[^?#]+))?"
)


def locate(url: str) -> Link | None:
    """Find the board behind a job link, or None when it is on a system we do not read."""
    parts = urlsplit(url.strip())
    address = f"{parts.netloc.lower()}{parts.path}"
    query = parse_qs(parts.query)

    if parts.netloc.endswith("greenhouse.io") and parts.path.startswith("/embed/job_app"):
        return Link("greenhouse", _first(query, "for"), _first(query, "token"))
    for pattern in (_WORKDAY, _WORKDAY_SHARED):
        if match := pattern.match(address):
            board = f"{match['tenant'].lower()}.{match['pod']}/{unquote(match['site'])}"
            path = (match["path"] or "").rstrip("/").removesuffix("/apply")
            return Link("workday", board, workday_id(path) if path else "")
    for system, regex in _PATTERNS:
        if match := regex.match(address):
            return Link(system, unquote(match["board"]).strip(), match["id"] or "")

    # Companies embed these two systems in their own site and pass the job's id along.
    if gh_id := _first(query, "gh_jid"):
        return Link("greenhouse", "", gh_id)
    if ashby_id := _first(query, "ashby_jid"):
        return Link("ashby", "", ashby_id)
    return None


def workday_id(path: str) -> str:
    """`/job/Austin/Engineer_JR-104-2` → `JR-104-2`: the part that survives a new title."""
    return unquote(path).rsplit("/", 1)[-1].rsplit("_", 1)[-1]


def _first(query: dict[str, list[str]], name: str) -> str:
    return query.get(name, [""])[0].strip()
