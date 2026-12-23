"""What is different since the last run.

The rule that matters: a job is closed when its board answers twice without it. A request that
fails says nothing about a job, so everything on that board stays as it was.
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from enum import Enum, auto

from job_radar.models import Record
from job_radar.state import Tracked

ANSWERS_WITHOUT_IT = 2
WATCHED = ("title", "type", "locations", "deadline", "payText", "textHash", "applyUrl")


class Seen(Enum):
    """What this run learned about a job that was open before and is not in today's results."""

    SILENT = auto()
    """Its board failed or was not asked."""
    UNCHANGED = auto()
    """Its board said that nothing is different from last time."""
    ABSENT = auto()
    """Its board answered without it."""


@dataclass(slots=True)
class Changes:
    new: list[Record] = field(default_factory=list)
    changed: list[tuple[Record, list[str]]] = field(default_factory=list)
    closed: list[Record] = field(default_factory=list)
    dropped: list[Record] = field(default_factory=list)
    """Still open, but its new wording no longer passes the gates."""
    open: dict[str, Tracked] = field(default_factory=dict)


def compare(
    before: Mapping[str, Tracked],
    today: Mapping[str, Tracked],
    *,
    absent: Mapping[str, Seen],
    skipped: Set[str],
    merged: Set[str],
    now: str,
) -> Changes:
    """`today` holds the jobs that passed; the other three say what became of the rest."""
    result = Changes()
    for key, job in today.items():
        old = before.get(key)
        if old is None:
            result.new.append(job.record)
        else:
            job.record["firstSeen"] = old.record["firstSeen"]
            if "backlog" in old.record["flags"]:
                job.record["flags"] = sorted({*job.record["flags"], "backlog"})
            if fields := [f for f in WATCHED if job.record.get(f) != old.record.get(f)]:
                result.changed.append((job.record, fields))
        result.open[key] = job

    for key, old in before.items():
        if key in today or key in merged:
            continue
        if key in skipped:
            result.dropped.append(old.record)
            continue
        seen = absent.get(key, Seen.SILENT)
        # An unchanged board that already left a job out once has now left it out twice.
        if seen is Seen.ABSENT or (seen is Seen.UNCHANGED and old.misses):
            old.misses += 1
        elif seen is Seen.UNCHANGED:
            old.record["lastSeen"] = now
        if old.misses >= ANSWERS_WITHOUT_IT:
            result.closed.append(old.record)
        else:
            result.open[key] = old
    return result
