"""Workday: every company has its own host, and a list that can only be paged or searched.

What the live system does, and what that means here:

- A page holds at most 20 jobs; asking for more is an error.
- Only the first page tells the total. Later pages say 0.
- The list has no text, no exact date and sometimes only "3 Locations", so each job that
  might matter needs one more call.
- The list is newest first, except that companies can pin jobs to the top. Some pin 40, all
  weeks old. A reader that stops at the first page it knows would never see their new jobs.

So there are two ways to read a board. Once a day it is read in full: every page up to
`READ_ALL` jobs, and above that the search box, once per search term, until two pages in a row
bring nothing relevant and new. In between only the news is read: from the top, past the
pinned jobs, to the first page where everything is known.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import quote

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.boards import workday_id
from job_radar.http import Fetcher
from job_radar.models import Job, parse_moment
from job_radar.places import with_country
from job_radar.text import html_to_text

PAGE = 20
READ_ALL = 400
DEEPEST = 2000
LOOK_FOR_PINNED = 3


class Workday:
    system: ClassVar[str] = "workday"
    boards_at_once: ClassVar[int] = 8

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        if ask.known:
            return await self._news(ref, ask, ask.known)
        jobs: dict[str, Job] = {}
        ages: list[int] = []
        items, total = await self._page(ref, ask.http, "", 0)
        in_full = total <= READ_ALL or not ask.searches
        pages = range(PAGE, min(total, DEEPEST), PAGE)
        self._add(ref, jobs, items)
        ages += map(_age, items)
        for offset in pages if in_full else pages[: LOOK_FOR_PINNED - 1]:
            items, _ = await self._page(ref, ask.http, "", offset)
            self._add(ref, jobs, items)
            ages += map(_age, items)
        if not in_full:
            for search in ask.searches:
                await self._search(ref, ask, search, jobs)
        complete = in_full and total <= DEEPEST
        return Listing(list(jobs.values()), complete=complete, pinned=count_pinned(ages))

    async def _news(self, ref: BoardRef, ask: Ask, known: Callable[[str], bool]) -> Listing:
        jobs: dict[str, Job] = {}
        for offset in range(0, DEEPEST, PAGE):
            items, _ = await self._page(ref, ask.http, "", offset)
            before = len(jobs)
            self._add(ref, jobs, items)
            found = list(jobs)[before:]
            if len(items) < PAGE or (offset >= ask.pinned and all(map(known, found))):
                break
        return Listing(list(jobs.values()), complete=False)

    async def _search(self, ref: BoardRef, ask: Ask, search: str, jobs: dict[str, Job]) -> None:
        offset, total, dull_pages = 0, 1, 0
        while offset < min(total, DEEPEST) and dull_pages < 2:
            items, count = await self._page(ref, ask.http, search, offset)
            total = count if offset == 0 else total
            before = len(jobs)
            self._add(ref, jobs, items)
            found = list(jobs.values())[before:]
            relevant = any(ask.worth_reading(job.title) for job in found)
            dull_pages = 0 if relevant else dull_pages + 1
            offset += PAGE

    async def _page(
        self, ref: BoardRef, http: Fetcher, search: str, offset: int
    ) -> tuple[list[dict[str, Any]], int]:
        body = {"appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": search}
        answer = (await http.post(f"{_api(ref.board)}/jobs", body)).json()
        return answer["jobPostings"] or [], answer.get("total") or 0

    def _add(self, ref: BoardRef, jobs: dict[str, Job], items: list[dict[str, Any]]) -> None:
        host, site = _split(ref.board)
        for item in items:
            path, title = item.get("externalPath"), item.get("title")
            if not path or not title:
                continue  # Workday sometimes returns a placeholder for a job being taken down.
            place = item.get("locationsText") or ""
            job = Job(
                system=self.system,
                board=ref.board,
                job_id=workday_id(path),
                company=ref.name or host.split(".")[0],
                title=title.strip(),
                apply_url=f"https://{host}/{site}{path}",
                locations=[] if re.fullmatch(r"\d+ Locations?", place) else [place] * bool(place),
                posted_at=_posted(item),
                posted_approx=True,
            )
            jobs.setdefault(job.job_id, job)

    async def read(self, job: Job, http: Fetcher) -> Job:
        _, site = _split(job.board)
        path = job.apply_url.split(f"/{site}/", 1)[1]
        # A posting that was taken down is "S22, permission denied", and not a 404.
        answer = (await http.get(f"{_api(job.board)}/{path}", gone_when=b'"S22"')).json()
        info = answer["jobPostingInfo"]
        country = (info.get("country") or {}).get("descriptor") or ""
        job.title = (info.get("title") or job.title).strip()
        job.text = html_to_text(info.get("jobDescription") or "")
        job.locations = [
            with_country(info.get("location") or "", country),
            *(info.get("additionalLocations") or []),
        ]
        if started := parse_moment(info.get("startDate")):
            job.posted_at, job.posted_approx = started, False
        job.deadline = parse_moment(info.get("endDate")) or job.deadline
        job.kind_hint = info.get("timeType") or ""
        if info.get("remoteType"):
            job.remote = "remote" in info["remoteType"].lower()
        if info.get("canApply") is False:
            job.source_flags = ["cannot_apply"]
        return job


def job_from_link(ref: BoardRef, link: str, title: str) -> Job | None:
    """A job known only from a link to it, for when the searches did not bring it up."""
    host, site = _split(ref.board)
    match = re.search(r"/(?:job|details)/([^?#]+?)(?:/apply)?/?(?:[?#]|$)", link)
    if not match:
        return None
    return Job(
        system=Workday.system,
        board=ref.board,
        job_id=workday_id(match[1]),
        company=ref.name,
        title=title,
        apply_url=f"https://{host}/{site}/job/{match[1]}",
    )


def _split(board: str) -> tuple[str, str]:
    """`acme.wd5/Careers` → `acme.wd5.myworkdayjobs.com`, `Careers`."""
    tenant, site = board.split("/", 1)
    return f"{tenant}.myworkdayjobs.com", site


def _api(board: str) -> str:
    host, site = _split(board)
    return f"https://{host}/wday/cxs/{host.split('.')[0]}/{quote(site)}"


def count_pinned(ages: list[int]) -> int:
    """The list starts over where a job is much newer than the one before it."""
    drops = [at for at in range(1, len(ages)) if ages[at] <= ages[at - 1] - 3]
    return drops[-1] if drops else 0


def _age(item: dict[str, Any]) -> int:
    """Days since posting, from words such as "Posted 30+ Days Ago"."""
    words = item.get("postedOn") or ""
    match = re.search(r"(\d+)\+? Days? Ago", words)
    return int(match[1]) if match else 1 if "Yesterday" in words else 0


def _posted(item: dict[str, Any]) -> datetime | None:
    """The list has no date, only an age. Reading the job replaces this with the real one."""
    if not item.get("postedOn"):
        return None
    today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    return today - timedelta(days=_age(item))
