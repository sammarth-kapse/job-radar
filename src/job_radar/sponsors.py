"""How many H-1B petitions each company had approved, from the USCIS Employer Data Hub.

USCIS publishes one CSV per fiscal year. Its rows are per office and tax ID, under the legal
name ("DATABRICKS INC", 9 rows), so they are added up per company. A match is `exact` when the
names are the same once legal forms are gone, and `close` when the legal name only adds general
words: Robinhood files as "ROBINHOOD MARKETS INC". A close match can be another company, so the
legal name is always shown. "No match" means "not found", never "does not sponsor".

The sums are kept next to the run's state, so every run can write `companies.json` for the
companies that have an open job right now.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from job_radar.models import Record, company_key

FILES = "https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-{year}.csv"
YEARS = (2022, 2023)
"""The newest whole year that is a file, and the part of the next one. Later years exist only in
the interactive tool; an export from it can be passed in by hand."""

_WHERE = {
    "the", "usa", "us", "america", "global", "group", "company", "inc", "corporation", "careers",
}  # fmt: skip
"""Words that a company adds to its own name on a job board."""
_GENERAL = _WHERE | {
    "com", "co", "corp", "opco", "pbc", "lp", "llp", "l", "p", "pllc", "americas", "north",
    "american", "of", "technologies", "technology", "tech", "systems", "services", "service",
    "solutions", "software", "holdings", "holding", "platforms", "labs", "enterprise",
    "enterprises", "markets", "semiconductor", "international", "network", "networks",
    "operating", "operations", "management",
}  # fmt: skip
"""Words that say nothing about which company it is. "Health" or "Robotics" would."""

STORE = Path("state") / "petitions.json.gz"
Petitions = dict[str, Record]
"""Company key → {"name": …, "years": {year: [approved, of those first-time, denied]}}."""


def read_petitions(text: str) -> Petitions:
    """Add up one CSV by company and year."""
    names: dict[str, Counter[str]] = {}
    years: dict[str, dict[str, list[int]]] = {}
    for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        fields = {
            name.strip().lower(): (value or "").strip() for name, value in row.items() if name
        }
        name = fields.get("employer") or fields.get("employer (petitioner) name") or ""
        key = company_key(name)
        if not key:
            continue
        first_time = _count(fields, "initial approval")
        sums = years.setdefault(key, {}).setdefault(fields["fiscal year"], [0, 0, 0])
        sums[0] += first_time + _count(fields, "continuing approval")
        sums[1] += first_time
        sums[2] += _count(fields, "initial denial") + _count(fields, "continuing denial")
        names.setdefault(key, Counter())[name] += 1
    return {
        key: {"name": names[key].most_common(1)[0][0], "years": found}
        for key, found in years.items()
    }


def _count(fields: dict[str, str], name: str) -> int:
    value = fields.get(name) or fields.get(f"{name}s") or "0"
    return int(value.replace(",", ""))


def add_petitions(store: Petitions, newer: Petitions) -> None:
    """A year that is read again replaces what was known of it."""
    for key, found in newer.items():
        known = store.setdefault(key, {"name": found["name"], "years": {}})
        known["years"].update(found["years"])


def load_petitions(folder: Path) -> Petitions:
    path = folder / STORE
    if not path.exists():
        return {}
    loaded: Petitions = json.loads(gzip.decompress(path.read_bytes()))
    return loaded


def save_petitions(folder: Path, petitions: Petitions) -> None:
    path = folder / STORE
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(petitions, ensure_ascii=False, separators=(",", ":"))
    path.write_bytes(gzip.compress(body.encode(), mtime=0))


def company_history(jobs: Iterable[Record], petitions: Petitions) -> dict[str, Record]:
    """The history of every company that has an open job, by company key."""
    names = {record["companyKey"]: record["company"] for record in jobs}
    by_core: dict[str, list[Record]] = {}
    for key, petitioner in petitions.items():
        by_core.setdefault(_core(key, _GENERAL), []).append(petitioner)
    history: dict[str, Record] = {}
    for key, name in sorted(names.items()):
        exact = petitions.get(key)
        found = exact or max(by_core.get(_core(key, _WHERE), []), key=_most_approved, default=None)
        if not key or found is None:
            continue
        # The newest file covers part of a year, so the year shown is the one with the most.
        years: dict[str, list[int]] = found["years"]
        year = max(years, key=lambda y: (years[y][0], y))
        approved, first_time, denied = years[year]
        history[key] = {
            "name": name,
            "matchedName": found["name"],
            "match": "exact" if exact else "close",
            "h1bYear": int(year),
            "h1bApprovals": approved,
            "h1bFirstTime": first_time,
            "h1bDenials": denied,
            "approvalsByYear": {y: years[y][0] for y in sorted(years)},
        }
    return history


def _core(key: str, words: set[str]) -> str:
    """The key without such words at its end: "robinhood-markets" → "robinhood"."""
    parts = key.removeprefix("the-").split("-")
    while len(parts) > 1 and parts[-1] in words:
        parts.pop()
    return "-".join(parts)


def _most_approved(petitioner: Record) -> int:
    years: dict[str, list[int]] = petitioner["years"]
    return max(approved for approved, _, _ in years.values())
