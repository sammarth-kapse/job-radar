"""What one run remembers for the next. It is stored beside the published files."""

from __future__ import annotations

import gzip
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from job_radar.models import Record

FILE = Path("state") / "state.json.gz"


@dataclass(slots=True)
class Tracked:
    """An open job: its public record, and what is needed to notice that it closed."""

    record: Record
    misses: int = 0
    """How many times in a row its board answered without it."""
    read_at: str = ""
    """When its own page was last read, for systems whose list leaves the text out."""


@dataclass(slots=True)
class BoardState:
    system: str
    board: str
    name: str = ""
    active: int = 0
    """Postings that the public lists show as open on this board."""
    status: str = ""
    problem: str = ""
    etag: str = ""
    last_tried: str = ""
    last_answered: str = ""
    last_full: str = ""
    """When the whole board was last read, as opposed to only its news."""
    pinned: int = 0
    refusals: int = 0
    """In a row. Each one doubles the time that the board is left alone."""
    jobs: int = 0
    guessed: bool = False
    """The link only gave a job's number, so the board's name was guessed from the company's."""

    @property
    def key(self) -> str:
        return f"{self.system}:{self.board}"


@dataclass(slots=True)
class PageHost:
    """A careers site outside the six systems: do its pages describe their jobs at all?"""

    pages: int = 0
    described: int = 0
    last_tried: str = ""


@dataclass(slots=True)
class State:
    fingerprint: str = ""
    """Of the rules the jobs were judged by. New rules mean every board is read in full."""
    boards: dict[str, BoardState] = field(default_factory=dict)
    open: dict[str, Tracked] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    """Key → gate, so that each skip is written to the log once. After `read:` when it took the
    job's own page to decide, so that the page is not read again on every run."""
    lists: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The public lists as last read: their etag and their rows."""
    page_hosts: dict[str, PageHost] = field(default_factory=dict)


def load_state(folder: Path) -> State:
    path = folder / FILE
    if not path.exists():
        return State()
    data = json.loads(gzip.decompress(path.read_bytes()))
    return State(
        fingerprint=data["fingerprint"],
        boards={key: BoardState(**value) for key, value in data["boards"].items()},
        open={key: Tracked(**value) for key, value in data["open"].items()},
        skipped=data["skipped"],
        lists=data["lists"],
        page_hosts={host: PageHost(**value) for host, value in data.get("page_hosts", {}).items()},
    )


def save_state(folder: Path, state: State) -> None:
    path = folder / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(asdict(state), ensure_ascii=False, separators=(",", ":"))
    path.write_bytes(gzip.compress(body.encode(), compresslevel=6, mtime=0))
