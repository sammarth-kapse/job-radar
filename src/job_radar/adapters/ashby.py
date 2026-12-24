"""Ashby: one call returns every job with its text and, when shown, structured pay.

A company can switch that feed off and keep its public careers page. Then the page is read: it
holds the list of jobs, and each job's own page holds the text.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar
from urllib.parse import quote

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher, NotFound
from job_radar.models import Job, Pay, PayUnit, parse_moment
from job_radar.places import with_country
from job_radar.sources.page import apply_posting, find_posting
from job_radar.text import html_to_text, tidy

API = "https://api.ashbyhq.com/posting-api/job-board"
CAREERS = "https://jobs.ashbyhq.com"
_PAGE_DATA = "window.__appData = "
UNITS: dict[str, PayUnit] = {
    "1 YEAR": "year",
    "1 MONTH": "month",
    "1 WEEK": "week",
    "1 DAY": "day",
    "1 HOUR": "hour",
}


class Ashby:
    system: ClassVar[str] = "ashby"
    boards_at_once: ClassVar[int] = 8

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        address = f"{API}/{quote(ref.board)}"
        try:
            reply = await ask.http.get(
                address, params={"includeCompensation": "true"}, etag=ask.etag
            )
        except NotFound:
            return Listing(await self._from_careers_page(ref, ask.http))
        if reply.unchanged:
            return Listing(etag=ask.etag, unchanged=True)
        items = [item for item in reply.json()["jobs"] if item.get("isListed", True)]
        return Listing([self._job(ref, item) for item in items], etag=reply.etag)

    async def read(self, job: Job, http: Fetcher) -> Job:
        posting = find_posting((await http.get(job.apply_url)).body.decode("utf-8", "replace"))
        if posting is None:
            raise NotFound("the page does not describe a job")
        apply_posting(job, posting)
        return job

    async def _from_careers_page(self, ref: BoardRef, http: Fetcher) -> list[Job]:
        page = (await http.get(f"{CAREERS}/{quote(ref.board)}")).body.decode("utf-8", "replace")
        _, found, rest = page.partition(_PAGE_DATA)
        data = json.JSONDecoder().raw_decode(rest)[0] if found else {}
        company = data.get("organization") or {}
        if not data.get("jobBoard") or not company.get("allowJobPostIndexing", True):
            raise NotFound("no public careers page")
        return [
            Job(
                system=self.system,
                board=ref.board,
                job_id=item["id"],
                company=ref.name or company.get("name") or ref.board,
                title=item["title"].strip(),
                apply_url=f"{CAREERS}/{quote(ref.board)}/{item['id']}",
                locations=[
                    place["locationName"]
                    for place in [item, *(item.get("secondaryLocations") or [])]
                    if place.get("locationName")
                ],
                remote=item.get("workplaceType") == "Remote",
                kind_hint=item.get("employmentType") or "",
            )
            for item in data["jobBoard"]["jobPostings"]
        ]

    def _job(self, ref: BoardRef, item: dict[str, Any]) -> Job:
        places = [_place(item)] + [_place(other) for other in item.get("secondaryLocations") or []]
        return Job(
            system=self.system,
            board=ref.board,
            job_id=item["id"],
            company=ref.name or ref.board,
            title=item["title"].strip(),
            apply_url=item["jobUrl"],
            locations=[place for place in places if place],
            remote=item.get("isRemote"),
            posted_at=parse_moment(item.get("publishedAt")),
            pay=_pay(item.get("compensation") or {}),
            text=tidy(item.get("descriptionPlain") or html_to_text(item["descriptionHtml"] or "")),
            kind_hint=item.get("employmentType") or "",
        )


def _place(item: dict[str, Any]) -> str:
    address = (item.get("address") or {}).get("postalAddress") or {}
    return with_country(item.get("location") or "", address.get("addressCountry") or "")


def _pay(compensation: dict[str, Any]) -> Pay | None:
    summary = compensation.get("compensationTierSummary")
    if not summary:
        return None
    for part in compensation.get("summaryComponents") or []:
        if part.get("compensationType") == "Salary":
            unit = UNITS.get(part.get("interval") or "")
            return Pay(summary, part.get("minValue"), part.get("maxValue"), unit)
    return Pay(summary)
