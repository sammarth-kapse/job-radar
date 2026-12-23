"""How many H-1B petitions each company had approved, from the USCIS Employer Data Hub.

USCIS publishes one CSV per fiscal year. Its rows are per office and tax ID, under the legal
name ("DATABRICKS INC", 9 rows), so they are added up per company. Matching is by exact name
once legal forms are gone. A company that trades under another name stays unmatched, and
"no match" means "not found", never "does not sponsor".
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from job_radar.models import Record, company_key

FILES = "https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-{year}.csv"
YEARS = (2022, 2023)
"""The newest whole year that is a file, and the part of the next one. Later years exist only in
the interactive tool; an export from it can be passed in by hand."""


@dataclass(slots=True)
class Petitions:
    names: Counter[str] = field(default_factory=Counter)
    approved: Counter[int] = field(default_factory=Counter)
    denied: Counter[int] = field(default_factory=Counter)
    first_time: Counter[int] = field(default_factory=Counter)
    """Approvals for people new to H-1B, as opposed to extensions and transfers."""


def read_petitions(files: Iterable[str]) -> dict[str, Petitions]:
    """Add up the rows of any number of yearly files, by company."""
    found: dict[str, Petitions] = defaultdict(Petitions)
    for text in files:
        for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
            fields = {
                name.strip().lower(): (value or "").strip() for name, value in row.items() if name
            }
            name = fields.get("employer") or fields.get("employer (petitioner) name") or ""
            if not company_key(name):
                continue
            year = int(fields["fiscal year"])
            petitions = found[company_key(name)]
            initial = _count(fields, "initial approval")
            petitions.names[name] += 1
            petitions.approved[year] += initial + _count(fields, "continuing approval")
            petitions.first_time[year] += initial
            petitions.denied[year] += _count(fields, "initial denial")
            petitions.denied[year] += _count(fields, "continuing denial")
    return dict(found)


def _count(fields: dict[str, str], name: str) -> int:
    value = fields.get(name) or fields.get(f"{name}s") or "0"
    return int(value.replace(",", ""))


def company_history(jobs: Iterable[Record], petitions: dict[str, Petitions]) -> dict[str, Record]:
    """The history of every company that has an open job, by company key."""
    names = {record["companyKey"]: record["company"] for record in jobs}
    history: dict[str, Record] = {}
    for key, name in sorted(names.items()):
        found = petitions.get(key)
        if not key or found is None:
            continue
        # The newest file can cover part of a year, so the year is the one with the most.
        year = max(found.approved, key=lambda y: (found.approved[y], y))
        history[key] = {
            "name": name,
            "matchedName": found.names.most_common(1)[0][0],
            "h1bYear": year,
            "h1bApprovals": found.approved[year],
            "h1bNewHires": found.first_time[year],
            "h1bDenials": found.denied[year],
            "byYear": {str(y): found.approved[y] for y in sorted(found.approved)},
        }
    return history
