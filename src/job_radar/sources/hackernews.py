"""The monthly "Who is hiring?" thread, through Hacker News' own API.

Each top-level comment is one company's ad, usually "Company | Role | Place | …". Comments are
read once: people edit them only for an hour or two.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Container
from typing import Any

from job_radar.http import Fetcher
from job_radar.models import Job, parse_moment
from job_radar.places import regions_of
from job_radar.text import html_to_text, snippet

API = "https://hacker-news.firebaseio.com/v0"
SYSTEM = "hn"


async def find_thread(http: Fetcher) -> dict[str, Any] | None:
    """The newest hiring thread. The same account also posts two other threads each month."""
    account = (await http.get(f"{API}/user/whoishiring.json")).json()
    for number in account["submitted"][:6]:
        item = (await http.get(f"{API}/item/{number}.json")).json() or {}
        if "who is hiring" in (item.get("title") or "").lower():
            return dict(item)
    return None


async def read_new_ads(http: Fetcher, thread: dict[str, Any], known: Container[str]) -> list[Job]:
    """Ads that were not read before."""
    board = str(thread["id"])

    async def one(number: int) -> Job | None:
        item = (await http.get(f"{API}/item/{number}.json")).json()
        return parse_ad(board, item) if item else None

    new = [n for n in thread.get("kids") or [] if f"{SYSTEM}:{board}:{n}" not in known]
    return [job for job in await asyncio.gather(*map(one, new)) if job]


def parse_ad(thread: str, item: dict[str, Any]) -> Job | None:
    if item.get("deleted") or item.get("dead") or not item.get("text"):
        return None
    text = html_to_text(item["text"])
    header = text.split("\n", 1)[0]
    parts = [part.strip() for part in re.split(r"\s*[|•]\s*|\s+[–—]\s+", header) if part.strip()]
    if len(parts) < 2:
        return None  # A reply or a question, not an ad.
    rest = parts[1:]
    places = [part for part in rest if regions_of(part) or re.search(r"\bremote\b", part, re.I)]
    roles = [part for part in rest if part not in places and "http" not in part]
    return Job(
        system=SYSTEM,
        board=thread,
        job_id=str(item["id"]),
        company=re.sub(r"\s*\(.*$|\s*https?://.*$", "", parts[0]).strip() or parts[0],
        title=snippet(" | ".join(roles) or header, 160),
        apply_url=f"https://news.ycombinator.com/item?id={item['id']}",
        locations=places,
        remote=True if re.search(r"\bremote\b", header, re.I) else None,
        posted_at=parse_moment(item.get("time")),
        text=text,
        ats="hn",
    )
