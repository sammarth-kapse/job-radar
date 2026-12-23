"""SmartRecruiters: pages of 100 with clean fields; the text needs one more call per job.

A company that does not exist gets the same "200, nothing found" as one with no openings, so
this system can report a board as empty but never as dead.
"""

from __future__ import annotations

from typing import Any, ClassVar

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher, NotFound
from job_radar.models import Job, parse_moment
from job_radar.text import html_to_text, tidy

API = "https://api.smartrecruiters.com/v1/companies"
PAGE = 100


class SmartRecruiters:
    system: ClassVar[str] = "smartrecruiters"
    boards_at_once: ClassVar[int] = 8

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        jobs: dict[str, Job] = {}
        etag: str | None = None
        offset, total = 0, 1
        while offset < total:
            reply = await ask.http.get(
                f"{API}/{ref.board}/postings",
                params={"limit": str(PAGE), "offset": str(offset)},
                # Newest first, and every page carries the total: if page one is the same,
                # so is the rest.
                etag=ask.etag if offset == 0 else None,
            )
            if reply.unchanged:
                return Listing(etag=ask.etag, unchanged=True)
            page = reply.json()
            if offset == 0:
                etag, total = reply.etag, page["totalFound"]
            for item in page["content"]:
                jobs[item["id"]] = self._job(ref, item)
            offset += PAGE
        return Listing(list(jobs.values()), etag=etag)

    async def read(self, job: Job, http: Fetcher) -> Job:
        item = (await http.get(f"{API}/{job.board}/postings/{job.job_id}")).json()
        if item.get("active") is False:
            raise NotFound("posting is no longer active")
        sections = (item.get("jobAd") or {}).get("sections") or {}
        parts: list[str] = []
        for section in sections.values():
            if section.get("text"):
                parts += [section.get("title") or "", html_to_text(section["text"])]
        job.text = tidy("\n".join(parts))
        job.apply_url = item.get("postingUrl") or job.apply_url
        return job

    def _job(self, ref: BoardRef, item: dict[str, Any]) -> Job:
        place = item.get("location") or {}
        country = (place.get("country") or "").upper()
        return Job(
            system=self.system,
            board=ref.board,
            job_id=item["id"],
            company=(item.get("company") or {}).get("name") or ref.name or ref.board,
            title=item["name"].strip(),
            apply_url=f"https://jobs.smartrecruiters.com/{ref.board}/{item['id']}",
            locations=[place["fullLocation"]] if place.get("fullLocation") else [],
            place_hints=[country] if country else [],
            remote=place.get("remote"),
            posted_at=parse_moment(item.get("releasedDate")),
            kind_hint=(item.get("typeOfEmployment") or {}).get("label") or "",
            level_hint=(item.get("experienceLevel") or {}).get("label") or "",
        )
