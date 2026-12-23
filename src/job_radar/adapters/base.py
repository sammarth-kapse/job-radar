"""The one interface that every job-board system is hidden behind."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ClassVar, Protocol

from job_radar.http import Fetcher
from job_radar.models import Job


@dataclass(frozen=True, slots=True)
class BoardRef:
    system: str
    board: str
    name: str = ""
    """Company name as other sources write it, for systems whose answer does not carry one."""

    @property
    def key(self) -> str:
        return f"{self.system}:{self.board}"


@dataclass(slots=True)
class Listing:
    """What one board said when asked for its jobs."""

    jobs: list[Job] = field(default_factory=list)
    etag: str | None = None
    unchanged: bool = False
    complete: bool = True
    """False when only a part was read: a job missing from it may still be open."""
    pinned: int | None = None
    """How many jobs the company keeps at the top of a list that is otherwise newest first."""


@dataclass(frozen=True, slots=True)
class Ask:
    """How the pipeline wants a board read."""

    http: Fetcher
    etag: str | None = None
    worth_reading: Callable[[str], bool] = lambda title: True
    """Tells a system that can only be searched when the results have stopped being relevant."""
    searches: tuple[str, ...] = ()
    known: Callable[[str], bool] | None = None
    """Set when only news is wanted: tells whether a job's id was seen before."""
    pinned: int = 0


class Adapter(Protocol):
    system: ClassVar[str]
    boards_at_once: ClassVar[int]
    """Systems on one shared host gain nothing from more; Workday gives each tenant its own."""

    async def list_jobs(self, ref: BoardRef, ask: Ask) -> Listing:
        """Raises `NotFound` when the board does not exist, `FetchError` when it did not answer."""
        ...

    async def read(self, job: Job, http: Fetcher) -> Job:
        """Fill in what the listing leaves out. Raises `NotFound` when the posting is gone."""
        ...
