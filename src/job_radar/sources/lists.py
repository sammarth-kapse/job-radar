"""Public job lists on GitHub: a source of jobs, and the way boards are discovered."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from job_radar.boards import locate
from job_radar.models import parse_moment

RAW = "https://raw.githubusercontent.com"
SIMPLIFY = {
    "newgrad": f"{RAW}/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "intern": f"{RAW}/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
}


@dataclass(frozen=True, slots=True)
class Row:
    """One line of a public list."""

    source: str
    row_id: str
    company: str
    title: str
    url: str
    locations: tuple[str, ...]
    active: bool
    posted_at: datetime | None = None
    posted_approx: bool = True
    terms: tuple[str, ...] = ()
    sponsorship: str = ""


@dataclass(slots=True)
class KnownBoard:
    system: str
    board: str
    name: str
    active: int = 0
    seen: int = 0


@dataclass(slots=True)
class _Tally:
    spellings: Counter[str] = field(default_factory=Counter)
    names: Counter[str] = field(default_factory=Counter)
    active: int = 0


def parse_simplify(source: str, rows: Iterable[dict[str, Any]]) -> list[Row]:
    return [
        Row(
            source=source,
            row_id=row["id"],
            company=row["company_name"].strip(),
            title=row["title"].strip(),
            url=row["url"].strip(),
            locations=tuple(row.get("locations") or ()),
            active=bool(row.get("active")) and bool(row.get("is_visible", True)),
            posted_at=parse_moment(row.get("date_posted")),
            terms=tuple(row.get("terms") or ()),
            sponsorship=row.get("sponsorship") or "",
        )
        for row in rows
    ]


def boards_in(rows: Iterable[Row]) -> list[KnownBoard]:
    """Every board the lists link to. Spellings that differ only in case are one board."""
    tallies: dict[tuple[str, str], _Tally] = defaultdict(_Tally)
    for row in rows:
        link = locate(row.url)
        if link is None or not link.board:
            continue
        tally = tallies[link.system, link.board.lower()]
        tally.spellings[link.board] += 1
        tally.names[row.company] += 1
        tally.active += row.active
    return [
        KnownBoard(
            system=system,
            board=tally.spellings.most_common(1)[0][0],
            name=tally.names.most_common(1)[0][0],
            active=tally.active,
            seen=tally.spellings.total(),
        )
        for (system, _), tally in sorted(tallies.items())
    ]
