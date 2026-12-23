"""Workday: every company has its own host, and a list that can only be paged or searched.

What the live system does, and what that means here:

- A page holds at most 20 jobs; asking for more is an error.
- Only the first page tells the total. Later pages say 0.
- The list has no text, no exact date and sometimes only "3 Locations", so each job that
  might matter needs one more call.
- Big companies have thousands of openings. Up to `READ_ALL` jobs the whole list is read.
  Above that the search box is used, once per search term, and each search stops when two
  pages in a row hold nothing relevant. The listing is then marked incomplete, because a job
  that a search did not return may still be open.
"""

from __future__ import annotations

import re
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
READ_ALL = 200
DEEPEST = 2000


class Workday:
    system: ClassVar[str] = "workday"
    boards_at_once: ClassVar[int] = 60

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        jobs: dict[str, Job] = {}
        first, total = await self._page(ref, ask.http, "", 0)
        if total <= READ_ALL or not ask.searches:
            self._add(ref, jobs, first)
            for offset in range(PAGE, min(total, DEEPEST), PAGE):
                items, _ = await self._page(ref, ask.http, "", offset)
                self._add(ref, jobs, items)
            return Listing(list(jobs.values()), complete=total <= DEEPEST)
        for search in ask.searches:
            await self._search(ref, ask, search, jobs)
        return Listing(list(jobs.values()), complete=False)

    async def _search(self, ref: BoardRef, ask: Ask, search: str, jobs: dict[str, Job]) -> None:
        offset, total, dull_pages = 0, 1, 0
        while offset < min(total, DEEPEST) and dull_pages < 2:
            items, count = await self._page(ref, ask.http, search, offset)
            total = count if offset == 0 else total
            self._add(ref, jobs, items)
            relevant = any(ask.worth_reading(item.get("title") or "") for item in items)
            dull_pages = 0 if relevant else dull_pages + 1
            offset += PAGE

    async def _page(
        self, ref: BoardRef, http: Fetcher, search: str, offset: int
    ) -> tuple[list[dict[str, Any]], int]:
        body = {"appliedFacets": {}, "limit": PAGE, "offset": offset, "searchText": search}
        answer = (await http.post(f"{_api(ref.board)}/jobs", body)).json()
        return answer.get("jobPostings") or [], answer.get("total") or 0

    def _add(self, ref: BoardRef, jobs: dict[str, Job], items: list[dict[str, Any]]) -> None:
        host, site = _split(ref.board)
        for item in items:
            path, title = item.get("externalPath"), item.get("title")
            if not path or not title:
                continue  # Workday sometimes returns a placeholder for a job being taken down.
            place = item.get("locationsText") or ""
            posted_at = _posted(item.get("postedOn") or "")
            job = Job(
                system=self.system,
                board=ref.board,
                job_id=workday_id(path),
                company=ref.name or host.split(".")[0],
                title=title.strip(),
                apply_url=f"https://{host}/{site}{path}",
                locations=[] if re.fullmatch(r"\d+ Locations?", place) else [place] * bool(place),
                posted_at=posted_at,
                posted_approx=True,
            )
            jobs.setdefault(job.job_id, job)

    async def read(self, job: Job, http: Fetcher) -> Job:
        _, site = _split(job.board)
        path = job.apply_url.split(f"/{site}/", 1)[1]
        answer = (await http.get(f"{_api(job.board)}/{path}")).json()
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


def _posted(words: str) -> datetime | None:
    """The list only says "Posted 8 Days Ago"; reading the job replaces this with a date."""
    today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    if "Today" in words:
        return today
    if "Yesterday" in words:
        return today - timedelta(days=1)
    match = re.search(r"(\d+)\+? Days? Ago", words)
    return today - timedelta(days=int(match[1])) if match else None
