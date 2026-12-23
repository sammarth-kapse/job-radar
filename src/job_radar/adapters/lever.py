"""Lever: one call returns every job, with the text split over several fields."""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import quote

from job_radar.adapters.base import Ask, BoardRef, Listing
from job_radar.http import Fetcher, NotFound
from job_radar.models import Job, Pay, PayUnit, parse_moment
from job_radar.places import with_country
from job_radar.text import html_to_text, tidy

# European companies live on a second host. Nothing in a board's name says which one it is.
HOSTS = ("https://api.lever.co", "https://api.eu.lever.co")
UNITS: dict[str, PayUnit] = {"year": "year", "month": "month", "week": "week", "hour": "hour"}


class Lever:
    system: ClassVar[str] = "lever"
    boards_at_once: ClassVar[int] = 8

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        for host in HOSTS:
            url = f"{host}/v0/postings/{quote(ref.board)}"
            try:
                reply = await ask.http.get(url, params={"mode": "json"}, etag=ask.etag)
            except NotFound:
                if host == HOSTS[-1]:
                    raise
                continue
            if reply.unchanged:
                return Listing(etag=ask.etag, unchanged=True)
            return Listing([self._job(ref, item) for item in reply.json()], etag=reply.etag)
        raise AssertionError("unreachable: the last host either answers or raises")

    async def read(self, job: Job, http: Fetcher) -> Job:
        return job

    def _job(self, ref: BoardRef, item: dict[str, Any]) -> Job:
        about = item.get("categories") or {}
        places = about.get("allLocations") or [about.get("location") or ""]
        country = item.get("country") or ""
        return Job(
            system=self.system,
            board=ref.board,
            job_id=item["id"],
            company=ref.name or ref.board,
            title=item["text"].strip(),
            apply_url=item["hostedUrl"],
            # The country belongs to the first place only: the others may be anywhere.
            locations=[with_country(places[0], country), *places[1:]] if places[0] else [],
            place_hints=[country] if country else [],
            remote={"remote": True, "onsite": False, "hybrid": False}.get(
                item.get("workplaceType") or ""
            ),
            posted_at=parse_moment(item.get("createdAt")),
            pay=_pay(item),
            text=_text(item),
            kind_hint=about.get("commitment") or "",
        )


def _text(item: dict[str, Any]) -> str:
    parts = [item.get("descriptionPlain") or html_to_text(item.get("description") or "")]
    for section in item.get("lists") or []:
        parts += [section.get("text") or "", html_to_text(section.get("content") or "")]
    parts.append(item.get("additionalPlain") or html_to_text(item.get("additional") or ""))
    return tidy("\n".join(parts))


def _pay(item: dict[str, Any]) -> Pay | None:
    pay = item.get("salaryRange")
    if not pay or not (pay.get("min") or pay.get("max")):
        return None
    interval = pay.get("interval") or ""
    unit = next((unit for word, unit in UNITS.items() if word in interval), None)
    low, high = pay.get("min"), pay.get("max")
    amounts = " - ".join(f"{amount:,.0f}" for amount in (low, high) if amount)
    return Pay(f"{pay.get('currency') or ''} {amounts} {interval}".strip(), low, high, unit)
