"""Ashby: one call returns every job with its text and, when shown, structured pay."""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import quote

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher
from job_radar.models import Job, Pay, PayUnit, parse_moment
from job_radar.places import with_country
from job_radar.text import html_to_text, tidy

API = "https://api.ashbyhq.com/posting-api/job-board"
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
        reply = await ask.http.get(
            f"{API}/{quote(ref.board)}", params={"includeCompensation": "true"}, etag=ask.etag
        )
        if reply.unchanged:
            return Listing(etag=ask.etag, unchanged=True)
        items = [item for item in reply.json()["jobs"] if item.get("isListed", True)]
        return Listing([self._job(ref, item) for item in items], etag=reply.etag)

    async def read(self, job: Job, http: Fetcher) -> Job:
        return job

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
