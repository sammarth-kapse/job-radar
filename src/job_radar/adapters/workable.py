"""Workable: the call behind its careers-page widget. `details=true` adds the text."""

from __future__ import annotations

from typing import Any, ClassVar

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher
from job_radar.models import Job, parse_moment
from job_radar.text import html_to_text

API = "https://apply.workable.com/api/v1/widget/accounts"


class Workable:
    system: ClassVar[str] = "workable"
    boards_at_once: ClassVar[int] = 4

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        reply = await ask.http.get(f"{API}/{ref.board}", params={"details": "true"}, etag=ask.etag)
        if reply.unchanged:
            return Listing(etag=ask.etag, unchanged=True)
        answer = reply.json()
        company = answer.get("name") or ref.name or ref.board
        # A job open in several places is listed once for each of them.
        jobs: dict[str, Job] = {}
        for item in answer["jobs"]:
            job = self._job(ref, company, item)
            known = jobs.setdefault(job.job_id, job)
            known.locations += [place for place in job.locations if place not in known.locations]
        return Listing(list(jobs.values()), etag=reply.etag)

    async def read(self, job: Job, http: Fetcher) -> Job:
        return job

    def _job(self, ref: BoardRef, company: str, item: dict[str, Any]) -> Job:
        places = item.get("locations") or [
            {"city": item.get("city"), "region": item.get("state"), "country": item.get("country")}
        ]
        named = [
            ", ".join(part for part in (p.get("city"), p.get("region"), p.get("country")) if part)
            for p in places
        ]
        return Job(
            system=self.system,
            board=ref.board,
            job_id=item["shortcode"],
            company=company.strip(),
            title=item["title"].strip(),
            apply_url=f"https://apply.workable.com/{ref.board}/j/{item['shortcode']}/",
            locations=[name for name in named if name],
            remote=item.get("telecommuting"),
            posted_at=parse_moment(item.get("published_on")),
            text=html_to_text(item.get("description") or ""),
            kind_hint=item.get("employment_type") or "",
            level_hint=item.get("experience") or "",
        )
