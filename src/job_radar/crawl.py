"""Reads many boards at once and says what each of them answered."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from job_radar.adapters import ADAPTERS, Ask, BoardRef, Listing
from job_radar.http import FetchError, NotFound, Refused, Stopped

Status = Literal["answered", "empty", "unchanged", "dead", "refused", "failed", "not_reached"]


@dataclass(slots=True)
class BoardResult:
    ref: BoardRef
    status: Status
    listing: Listing = field(default_factory=Listing)
    problem: str = ""

    @property
    def spoke(self) -> bool:
        """True when the board itself answered, so that a missing job means something."""
        return self.status in ("answered", "empty", "unchanged", "dead")


@dataclass(frozen=True, slots=True)
class Clock:
    """The time budget of a run. Boards not reached in time are first in line next time."""

    ends_at: float

    @classmethod
    def minutes(cls, amount: float) -> Clock:
        return cls(asyncio.get_running_loop().time() + amount * 60)

    @property
    def expired(self) -> bool:
        return asyncio.get_running_loop().time() >= self.ends_at


async def read_board(ref: BoardRef, ask: Ask) -> BoardResult:
    try:
        listing = await ADAPTERS[ref.system].list_jobs(ref, ask)
    except NotFound as error:
        return BoardResult(ref, "dead", problem=str(error))
    except Stopped as error:
        return BoardResult(ref, "not_reached", problem=str(error))
    except Refused as error:
        return BoardResult(ref, "refused", problem=str(error))
    except FetchError as error:
        return BoardResult(ref, "failed", problem=str(error))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        # The answer had a shape we do not know. That is our problem, not a closed board.
        return BoardResult(ref, "failed", problem=f"unexpected answer: {error!r}"[:200])
    if listing.unchanged:
        return BoardResult(ref, "unchanged", listing)
    return BoardResult(ref, "answered" if listing.jobs else "empty", listing)
