"""Any other careers page: the `JobPosting` block that sites publish for search engines."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from job_radar import USER_AGENT
from job_radar.http import Fetcher, FetchError, NotFound
from job_radar.models import Job, Pay, PayUnit, parse_moment
from job_radar.text import html_to_text

# Sites whose terms rule out automated reading. A list may link to them; we do not follow.
NEVER = ("linkedin.com", "indeed.com", "glassdoor.com", "joinhandshake.com", "ziprecruiter.com")
_BLOCK = re.compile(
    r"<script[^>]*type\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", re.I | re.S
)
_UNITS: dict[str, PayUnit] = {
    "YEAR": "year", "MONTH": "month", "WEEK": "week", "DAY": "day", "HOUR": "hour",
}  # fmt: skip


class PageReader:
    """Reads single careers pages, where the site's robots.txt allows it."""

    def __init__(self, http: Fetcher) -> None:
        self._http = http
        self._rules: dict[str, RobotFileParser] = {}

    async def read(self, job: Job) -> bool:
        """Fill the job in from its page. False when the page does not describe it."""
        url, host = job.apply_url, urlsplit(job.apply_url).netloc.lower()
        if host.endswith(NEVER) or not await self._allowed(url):
            return False
        # iCIMS shows the posting in a frame inside its page, and the metadata is in the frame.
        frame = {"in_iframe": "1"} if host.endswith(".icims.com") else None
        reply = await self._http.get(url.split("?")[0] if frame else url, params=frame)
        posting = find_posting(reply.body.decode("utf-8", errors="replace"))
        if posting is None:
            return False
        apply_posting(job, posting)
        return True

    async def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        site = f"{parts.scheme}://{parts.netloc}"
        if site not in self._rules:
            rules = RobotFileParser()
            self._rules[site] = rules
            try:
                reply = await self._http.get(f"{site}/robots.txt")
                rules.parse(reply.body.decode("utf-8", errors="replace").splitlines())
            except NotFound:
                rules.parse([])  # No rules means no objection.
            except FetchError:
                rules.parse(["User-agent: *", "Disallow: /"])
        return self._rules[site].can_fetch(USER_AGENT, url)


def find_posting(page: str) -> dict[str, Any] | None:
    for block in _BLOCK.findall(page):
        try:
            data = json.loads(block.strip(), strict=False)
        except ValueError:
            continue
        for item in _items(data):
            kind = item.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                return item
    return None


def _items(data: Any) -> Iterator[dict[str, Any]]:
    if isinstance(data, list):
        for part in data:
            yield from _items(part)
    elif isinstance(data, dict):
        yield data
        yield from _items(data.get("@graph", []))


def apply_posting(job: Job, posting: dict[str, Any]) -> None:
    markup = str(posting.get("description") or "")
    job.text = html_to_text(unescape(markup) if "&lt;" in markup else markup)
    if posted := parse_moment(posting.get("datePosted")):
        job.posted_at, job.posted_approx = posted, False
    closes = parse_moment(posting.get("validThrough"))
    # Many sites leave a date from long ago in this field while the job is still open.
    if closes and closes > datetime.now(UTC):
        job.deadline = closes
    job.pay = _pay(posting.get("baseSalary")) or job.pay
    kinds = posting.get("employmentType") or ""
    job.kind_hint = " ".join(kinds) if isinstance(kinds, list) else str(kinds)
    if not job.locations:
        job.locations = _places(posting.get("jobLocation"))
    if posting.get("jobLocationType") == "TELECOMMUTE":
        job.remote = True


def _places(value: Any) -> list[str]:
    places = value if isinstance(value, list) else [value]
    found: list[str] = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, str):
            found.append(address)
        elif isinstance(address, dict):
            country = address.get("addressCountry") or ""
            country = country.get("name") or "" if isinstance(country, dict) else country
            parts = [address.get("addressLocality"), address.get("addressRegion"), country]
            found.append(", ".join(str(part) for part in parts if part))
    return [place for place in found if place]


def _pay(value: Any) -> Pay | None:
    if not isinstance(value, dict) or not isinstance(value.get("value"), dict):
        return None
    amount = value["value"]
    try:
        low = float(amount.get("minValue") or amount.get("value") or 0)
        high = float(amount.get("maxValue") or low)
    except (TypeError, ValueError):
        return None
    if low <= 0:
        return None
    unit = _UNITS.get(str(amount.get("unitText") or "").upper())
    currency = str(value.get("currency") or "")
    return Pay(f"{currency} {low:,.0f} - {high:,.0f} {unit or ''}".strip(), low, high, unit)
