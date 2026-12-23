"""The shapes that travel through the pipeline.

A `Job` is what every adapter produces, whatever the source looked like. `Job.record()` is
the public form: the JSON line that ends up in `open.jsonl`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

JobType = Literal["FT", "Intern"]
Level = Literal["intern", "new_grad", "entry", "mid", "senior", "staff"]
Verdict = Literal["pass", "unclear", "skip"]
PayUnit = Literal["year", "month", "week", "day", "hour"]

Record = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Pay:
    text: str
    low: float | None = None
    high: float | None = None
    unit: PayUnit | None = None


@dataclass(frozen=True, slots=True)
class Gate:
    """One gate's answer, with the words in the posting that led to it."""

    result: Verdict
    name: str
    evidence: str = ""


@dataclass(slots=True)
class Job:
    system: str
    board: str
    job_id: str
    company: str
    title: str
    apply_url: str
    locations: list[str] = field(default_factory=list)
    remote: bool | None = None
    posted_at: datetime | None = None
    posted_approx: bool = False
    deadline: datetime | None = None
    pay: Pay | None = None
    text: str | None = None
    """Plain text of the posting. None means "not read yet", which is not the same as empty."""

    # What the source says about itself, used as a hint when the title does not settle it.
    kind_hint: str = ""
    level_hint: str = ""
    place_hints: list[str] = field(default_factory=list)
    ats: str = ""
    source_flags: list[str] = field(default_factory=list)

    # Filled in by the pipeline.
    type: JobType = "FT"
    level: Level | None = None
    region: str | None = None
    flags: list[str] = field(default_factory=list)
    gate: Gate = Gate("unclear", "not_checked")
    other_keys: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.system}:{self.board}:{self.job_id}"

    @property
    def board_key(self) -> str:
        return f"{self.system}:{self.board}"

    def flag(self, name: str) -> None:
        if name not in self.flags:
            self.flags.append(name)

    def text_hash(self) -> str:
        """Changes when a reader would see a difference, and not when only markup moved."""
        words = re.sub(r"\s+", " ", (self.text or "")).strip().lower()
        return hashlib.sha256(words.encode()).hexdigest()[:16]

    def record(self, first_seen: str, last_seen: str) -> Record:
        pay = self.pay
        return {
            "key": self.key,
            "company": self.company,
            "companyKey": company_key(self.company),
            "title": self.title,
            "type": self.type,
            "level": self.level,
            "region": self.region,
            "locations": self.locations,
            "remote": self.remote,
            "postedAt": iso(self.posted_at),
            "postedApprox": self.posted_approx,
            "deadline": iso(self.deadline),
            "firstSeen": first_seen,
            "lastSeen": last_seen,
            "applyUrl": self.apply_url,
            "ats": self.ats or self.system,
            "payText": pay.text if pay else None,
            "payMin": pay.low if pay else None,
            "payMax": pay.high if pay else None,
            "payUnit": pay.unit if pay else None,
            "flags": sorted({*self.flags, *self.source_flags}),
            "gate": {
                "result": self.gate.result,
                "name": self.gate.name,
                "evidence": self.gate.evidence,
            },
            "textHash": self.text_hash() if self.text is not None else None,
            "otherKeys": self.other_keys,
        }


_LEGAL_FORMS = re.compile(
    r"\b(incorporated|inc|llc|l\.l\.c|ltd|limited|corporation|corp|gmbh|plc|co)\b\.?$"
)


def key_parts(key: str) -> tuple[str, str]:
    """`ashby:Acme Inc:42` → `ashby:Acme Inc`, `42`."""
    board, _, job_id = key.rpartition(":")
    return board, job_id


def company_key(name: str) -> str:
    """`Acme Robotics, Inc.` and `acme robotics` are the same company."""
    slug = _LEGAL_FORMS.sub("", name.lower().replace("&", " and ").strip(" .,"))
    return re.sub(r"[^a-z0-9]+", "-", slug).strip("-")


def iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def parse_moment(value: object) -> datetime | None:
    """Read the date forms that job boards use."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 10**11 else value
        return datetime.fromtimestamp(seconds, UTC)
    words = str(value).strip().replace("Z", "+00:00")
    try:
        if len(words) == 10:
            return from_date(date.fromisoformat(words))
        moment = datetime.fromisoformat(words)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def from_date(day: date) -> datetime:
    """Noon UTC, because that is the same calendar day everywhere from Honolulu to Tokyo.

    Midnight would turn "closes December 31" into December 30 for every reader in America.
    """
    return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
