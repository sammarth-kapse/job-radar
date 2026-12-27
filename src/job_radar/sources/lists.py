"""Public job lists on GitHub: a source of jobs, and the way boards are discovered."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from html import unescape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from job_radar.boards import locate
from job_radar.models import Job, company_key, iso, parse_moment

RAW = "https://raw.githubusercontent.com"
SIMPLIFY = {
    "newgrad": f"{RAW}/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "intern": f"{RAW}/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
}

SPEEDYAPPLY = f"{RAW}/speedyapply/2027-SWE-College-Jobs/main/INTERN_INTL.md"

INTERNSHIPS = ("intern", "intl")
"""The lists that hold internships only."""

# Names for the systems behind other careers pages, for the `ats` field only.
_HOSTS = {
    "oraclecloud.com": "oracle", "icims.com": "icims", "eightfold.ai": "eightfold",
    "ultipro.com": "ukg", "jobvite.com": "jobvite", "paylocity.com": "paylocity",
    "bamboohr.com": "bamboohr", "rippling.com": "rippling", "avature.net": "avature",
    "dayforcehcm.com": "dayforce", "successfactors": "successfactors", "adp.com": "adp",
    "greenhouse.io": "greenhouse", "lever.co": "lever", "ashbyhq.com": "ashby",
    "smartrecruiters.com": "smartrecruiters", "workable.com": "workable",
    "myworkday": "workday", "amazon": "amazon",
}  # fmt: skip

# What a link carries after the `?` that says nothing about which job it leads to: where a
# visitor came from, and how the page should look.
_ASIDE = re.compile(
    r"utm_\w+|ref|src|source|\w+[-_](?:src|source)|trk|\w*clid"
    r"|lang|locale|embed|mobile|needsredirect|in_iframe|icims|ats|nl|fr|oga",
    re.I,
)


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

    @property
    def address(self) -> str:
        """One job, one address. ADP, IBM, UKG, Taleo and others put the job's number after the
        `?`, so all of that counts except what only tracks a visitor or styles the page."""
        parts = urlsplit(self.url)
        asked = parse_qsl(parts.query, keep_blank_values=True)
        query = urlencode(sorted(pair for pair in asked if not _ASIDE.fullmatch(pair[0])))
        return f"{parts.netloc.lower()}{parts.path.rstrip('/')}?{query}#{parts.fragment}"

    def dump(self) -> dict[str, Any]:
        """As plain JSON. Closed rows only matter for the board they link to."""
        return {**asdict(self), "posted_at": iso(self.posted_at)}

    @classmethod
    def load(cls, data: dict[str, Any]) -> Row:
        moment = parse_moment(data["posted_at"])
        lists = {name: tuple(data[name]) for name in ("locations", "terms")}
        return cls(**{**data, **lists, "posted_at": moment})

    def to_job(self) -> Job:
        host = urlsplit(self.url).netloc.lower()
        job = Job(
            system="list",
            board=self.source,
            job_id=self.row_id,
            company=self.company,
            title=self.title,
            apply_url=self.url,
            locations=list(self.locations),
            posted_at=self.posted_at,
            posted_approx=True,
            kind_hint="Intern" if self.source in INTERNSHIPS else "",
            ats=next((name for part, name in _HOSTS.items() if part in host), "other"),
        )
        for term in self.terms:
            job.source_flags.append(f"term:{term.lower().replace(' ', '_')}")
        return job


@dataclass(slots=True)
class KnownBoard:
    system: str
    board: str
    name: str
    active: int = 0
    seen: int = 0
    guessed: bool = False


@dataclass(slots=True)
class _Tally:
    spellings: Counter[str] = field(default_factory=Counter)
    names: Counter[str] = field(default_factory=Counter)
    active: int = 0
    known_by_name: bool = False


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
        )
        for row in rows
    ]


_CELL_LINK = re.compile(r'<a href="([^"]+)"')
_TAGS = re.compile(r"<[^>]+>")


def parse_speedyapply(page: str, today: datetime) -> list[Row]:
    """A Markdown table: company, position, place, link, age in days."""
    rows: list[Row] = []
    for line in page.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        link = _CELL_LINK.search(cells[-2]) if len(cells) >= 5 else None
        if link is None:
            continue
        company, title, place = (_TAGS.sub("", cell).strip() for cell in cells[:3])
        age = re.fullmatch(r"(\d+)d", cells[-1])
        rows.append(
            Row(
                source="intl",
                row_id=hashlib.sha256(link[1].encode()).hexdigest()[:12],
                company=unescape(company),
                title=unescape(title),
                url=unescape(link[1]),
                # "Hanoi, Vietnam +1" says how many more places there are, not which.
                locations=tuple(filter(None, [re.sub(r"\s*\+\d+$", "", unescape(place))])),
                active=True,
                posted_at=today - timedelta(days=int(age[1])) if age else None,
            )
        )
    return rows


def boards_in(rows: Iterable[Row]) -> list[KnownBoard]:
    """Every board the lists link to. Spellings that differ only in case are one board.

    Companies such as Stripe link to their own site and pass only the job's number along. Most
    of them use their plain name as the board's name, so that is tried. A wrong guess is a
    404, asked for once a day.
    """
    tallies: dict[tuple[str, str], _Tally] = defaultdict(_Tally)
    for row in rows:
        link = locate(row.url)
        if link is None or (not link.board and not link.job_id):
            continue
        name = link.board or company_key(row.company).replace("-", "")
        tally = tallies[link.system, name.lower()]
        tally.known_by_name |= bool(link.board)
        tally.spellings[name] += 1
        tally.names[row.company] += 1
        tally.active += row.active
    return [
        KnownBoard(
            system=system,
            board=tally.spellings.most_common(1)[0][0],
            name=tally.names.most_common(1)[0][0],
            active=tally.active,
            seen=tally.spellings.total(),
            guessed=not tally.known_by_name,
        )
        for (system, _), tally in sorted(tallies.items())
    ]
