"""Greenhouse: one call returns every job with its text. Boards on job-boards.eu work too."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher
from job_radar.models import Job, parse_moment
from job_radar.text import escaped_html_to_text

API = "https://boards-api.greenhouse.io/v1/boards"
_KIND_FIELD = re.compile(r"\b(employment|worker|worker sub|requisition|job|time) type\b", re.I)


class Greenhouse:
    system: ClassVar[str] = "greenhouse"
    boards_at_once: ClassVar[int] = 8

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        reply = await ask.http.get(
            f"{API}/{ref.board}/jobs", params={"content": "true"}, etag=ask.etag
        )
        if reply.unchanged:
            return Listing(etag=ask.etag, unchanged=True)
        jobs = [self._job(ref, item) for item in reply.json()["jobs"]]
        return Listing(jobs, etag=reply.etag)

    async def read(self, job: Job, http: Fetcher) -> Job:
        return job

    def _job(self, ref: BoardRef, item: dict[str, Any]) -> Job:
        offices = item.get("offices") or []
        return Job(
            system=self.system,
            board=ref.board,
            job_id=str(item["id"]),
            company=(item.get("company_name") or ref.name or ref.board).strip(),
            title=item["title"].strip(),
            apply_url=item["absolute_url"],
            locations=split_places((item.get("location") or {}).get("name") or ""),
            place_hints=[office.get("location") or office["name"] for office in offices],
            posted_at=parse_moment(item.get("first_published") or item.get("updated_at")),
            posted_approx=not item.get("first_published"),
            deadline=parse_moment(item.get("application_deadline")),
            text=escaped_html_to_text(item.get("content") or ""),
            kind_hint=kind_in(item.get("metadata") or []),
        )


def kind_in(fields: list[dict[str, Any]]) -> str:
    """Companies add fields of their own. Some name the kind of job only there: Jane Street's
    interns apply to a "Software Engineer" whose Employment Type is "Summer Internship"."""
    values = (field["value"] for field in fields if _KIND_FIELD.search(field.get("name") or ""))
    return " / ".join(value for value in values if isinstance(value, str))


def split_places(name: str) -> list[str]:
    """Companies put several places in one free-text field, with many kinds of separator."""
    parts = re.split(r"\s*(?:[•;|]|\s/\s|\sor\s|\s&\s|\sand\s)\s*", name)
    return [part.strip(" ,") for part in parts if part.strip(" ,")]
