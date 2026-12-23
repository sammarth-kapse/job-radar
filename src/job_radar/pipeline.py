"""One run: read every source, judge what came back, and compare it with the last run."""

from __future__ import annotations

import asyncio
import math
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from job_radar import facts, gates, places
from job_radar.adapters import ADAPTERS, Ask, BoardRef
from job_radar.adapters.smartrecruiters import SmartRecruiters
from job_radar.adapters.workday import Workday, job_from_link
from job_radar.boards import Link, locate
from job_radar.compare import Changes, Seen, compare
from job_radar.crawl import BoardResult, Clock, read_board
from job_radar.dedupe import merge_copies
from job_radar.gates import judge
from job_radar.http import Fetcher, FetchError, NotFound
from job_radar.models import Gate, Job, company_key, iso, key_parts, parse_moment
from job_radar.profile import Profile
from job_radar.sources import hackernews
from job_radar.sources.lists import (
    SIMPLIFY,
    SPEEDYAPPLY,
    Row,
    boards_in,
    parse_simplify,
    parse_speedyapply,
)
from job_radar.sources.page import PageReader
from job_radar.state import BoardState, State, Tracked

OTHER = "other"
"""Everything that is not a company board: single pages on other sites, and the hiring thread."""
EVERYTHING = (*ADAPTERS, OTHER)
RUNS_PER_DAY = 12
LONGEST_REST = timedelta(days=8)
TRUSTED_FOR = timedelta(days=2)
ONCE_A_DAY = timedelta(hours=20)
READS_AT_ONCE = 4
READ = "read:"
LISTS_WITHOUT_TEXT = {SmartRecruiters.system, Workday.system}


@dataclass(slots=True)
class Skip:
    job: Job
    gate: Gate
    read: bool = True
    """Whether it took the job's own page to decide."""


@dataclass(slots=True)
class Today:
    """Everything this run learned, before it is compared with the last one."""

    jobs: dict[str, Tracked] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    skips: dict[str, Skip] = field(default_factory=dict)
    results: dict[str, BoardResult] = field(default_factory=dict)
    ids: dict[tuple[str, str], str] = field(default_factory=dict)
    """(system, job id) → key, for links that do not say which board they are on."""
    first_answers: set[str] = field(default_factory=set)
    """Boards that answered for the first time ever: their jobs are backlog, not news."""
    problems: dict[str, str] = field(default_factory=dict)
    pages_read: Counter[str] = field(default_factory=Counter)
    gone: set[str] = field(default_factory=set)
    """Jobs whose own page says that they are no longer there."""
    replaced: set[str] = field(default_factory=set)
    """Jobs known from a list, whose own board has now brought them in."""


def rules_fingerprint(profile: Profile) -> str:
    """Of the profile and of the code that applies it."""
    source = b"".join(Path(str(module.__file__)).read_bytes() for module in (facts, gates, places))
    return f"{profile.fingerprint}-{zlib.crc32(source):08x}"


class Pipeline:
    def __init__(
        self,
        profile: Profile,
        state: State,
        http: Fetcher,
        clock: Clock,
        now: datetime,
        systems: Collection[str] = EVERYTHING,
    ) -> None:
        self.profile = profile
        self.state = state
        self.http = http
        self.clock = clock
        self.now = now
        self.systems = systems
        self.stamp = iso(now) or ""
        self.today = Today()
        self.pages = PageReader(http)
        self._in_full: set[str] = set()
        self.same_rules = state.fingerprint == rules_fingerprint(profile)
        self._by_lower = {key.lower(): board for key, board in state.boards.items()}
        self._merged_into = {
            other: key for key, job in state.open.items() for other in job.record["otherKeys"]
        }

    async def run(self) -> Changes:
        rows = await self.read_lists()
        self.note_boards(rows)
        lanes = {name: asyncio.Semaphore(a.boards_at_once) for name, a in ADAPTERS.items()}

        async def in_lane(board: BoardState) -> None:
            async with lanes[board.system]:
                await self.read_board(board)

        async with asyncio.TaskGroup() as tasks:
            for board in self.boards_due():
                tasks.create_task(in_lane(board))
            if OTHER in self.systems:
                tasks.create_task(self.read_hackernews())
        waiting, pages = self.take_rows(rows) if OTHER in self.systems else ([], [])
        await asyncio.gather(self.read_each(waiting), self.read_again(), self.read_pages(pages))
        return self.conclude()

    # --- What to read -------------------------------------------------------------------------

    async def read_lists(self) -> list[Row]:
        """The public lists. When one cannot be read, its last known rows are used."""
        rows: list[Row] = []
        for name, url in {**SIMPLIFY, "intl": SPEEDYAPPLY}.items():
            known = self.state.lists.get(name, {})
            try:
                reply = await self.http.get(url, etag=known.get("etag"))
                if not reply.unchanged:
                    fresh = (
                        parse_speedyapply(reply.body.decode(), self.now)
                        if name == "intl"
                        else parse_simplify(name, reply.json())
                    )
                    # Closed rows matter once, for the boards they link to. Those are remembered
                    # on their own, so only the open rows are kept.
                    known = {"etag": reply.etag, "rows": [r.dump() for r in fresh if r.active]}
                    self.state.lists[name] = known
                    rows += [row for row in fresh if not row.active]
            except (FetchError, KeyError, TypeError) as error:
                self.today.problems[f"list:{name}"] = str(error)
            rows += [Row.load(row) for row in known.get("rows", [])]
        return rows

    def note_boards(self, rows: list[Row]) -> None:
        """Add boards seen for the first time, and refresh which ones have something open."""
        for board in self.state.boards.values():
            board.active = 0
        for found in boards_in(rows):
            board = self.board(f"{found.system}:{found.board}")
            board.name, board.active, board.guessed = found.name, found.active, found.guessed
        for key in self.profile.always:
            self.board(key)
        if not self.same_rules:
            for board in self.state.boards.values():
                board.etag = ""

    def board(self, key: str) -> BoardState:
        """The board with this key, whatever its capitals. Added when it is not known yet."""
        known = self._by_lower.get(key.lower())
        if known is None:
            system, name = key.split(":", 1)
            known = BoardState(system, name)
            self.state.boards[key] = self._by_lower[key.lower()] = known
        return known

    def boards_due(self) -> list[BoardState]:
        """Boards with something open on every run, the rest once a day.

        Whatever happens once a day is spread by age: each run takes the ones that waited
        longest. A dropped run then only delays them, where fixed time slots would lose a day.
        """
        always = {key.lower() for key in self.profile.always}
        wanted = {company_key(name) for name in self.profile.companies}

        def is_priority(board: BoardState) -> bool:
            named = board.key.lower() in always or company_key(board.name) in wanted
            return (board.active > 0 or named) and board.status != "dead"

        boards = [
            board
            for board in self.state.boards.values()
            if board.system in self.systems and not self.is_resting(board)
        ]
        priority = [board for board in boards if is_priority(board)]
        rest = [board for board in boards if not is_priority(board)]
        self._in_full = {
            board.key
            for board in self._daily_share(priority, lambda board: board.last_full)
            if board.system == Workday.system
        }
        due = self._daily_share(rest, lambda board: board.last_tried)
        self._in_full |= {board.key for board in due}
        # News first. Boards that were never read come next, then the full reads.
        order = {True: 1, False: 0}
        priority.sort(key=lambda board: (order[board.key in self._in_full], board.last_tried))
        return priority + due

    def _daily_share(
        self, boards: list[BoardState], last: Callable[[BoardState], str]
    ) -> list[BoardState]:
        """Those not done within a day, oldest first: a tenth of all, plus any never done."""
        waiting = sorted((b for b in boards if self._is_older(last(b), ONCE_A_DAY)), key=last)
        never = sum(not last(board) for board in waiting)
        return waiting[: never + math.ceil(len(boards) / (RUNS_PER_DAY - 2))]

    def is_resting(self, board: BoardState) -> bool:
        """A board that refused is left alone for a day, then two, then four, then eight."""
        if not board.refusals:
            return False
        rest = min(timedelta(days=2 ** (board.refusals - 1)), LONGEST_REST)
        return not self._is_older(board.last_tried, rest)

    def _is_older(self, stamp: str, age: timedelta) -> bool:
        moment = parse_moment(stamp)
        return moment is None or self.now - moment >= age

    # --- Company boards -----------------------------------------------------------------------

    async def read_board(self, board: BoardState) -> None:
        ref = BoardRef(board.system, board.board, board.name)
        if self.clock.expired:
            self.today.results[ref.key] = BoardResult(ref, "not_reached")
            return
        news_only = board.system == Workday.system and board.key not in self._in_full
        ask = Ask(
            self.http,
            etag=board.etag or None,
            worth_reading=self.worth_reading,
            searches=self.profile.searches,
            known=(lambda job_id: self.is_known(f"{ref.key}:{job_id}")) if news_only else None,
            pinned=board.pinned,
        )
        try:
            async with asyncio.timeout_at(self.clock.ends_at):
                result = await read_board(ref, ask)
        except TimeoutError:
            result = BoardResult(ref, "not_reached", problem="the run ended first")
        self.today.results[ref.key] = result
        if result.status == "not_reached":
            return  # Not asked, or not to the end: nothing is known, and it is first in line.
        board.refusals = board.refusals + 1 if result.status == "refused" else 0
        if result.spoke and not board.last_answered:
            self.today.first_answers.add(ref.key)
        board.status, board.problem, board.last_tried = result.status, result.problem, self.stamp
        if not result.spoke:
            return
        board.last_answered = self.stamp
        if result.status == "unchanged":
            return
        if not news_only:
            board.last_full = self.stamp
            board.jobs = len(result.listing.jobs)
            board.pinned = result.listing.pinned or 0
        board.etag = result.listing.etag or ""
        await self.read_each([job for job in result.listing.jobs if not self.take(job)])

    def is_known(self, key: str) -> bool:
        return self.same_rules and (
            key in self.state.open or key in self.state.skipped or key in self._merged_into
        )

    def worth_reading(self, title: str) -> bool:
        titles = self.profile.titles
        return bool(titles.want.search(title)) and not titles.never.search(title)

    def take(self, job: Job) -> bool:
        """Judge a job from what is known. False when its own page has to be read first."""
        self.today.ids[job.system, job.job_id] = job.key
        if job.text is not None:
            self.settle(job)
            return True
        if self.same_rules:
            decided = self.state.skipped.get(job.key, "")
            if decided.startswith(READ):
                self.today.skips[job.key] = Skip(job, Gate("skip", decided.removeprefix(READ)))
                return True
            if old := self.state.open.get(job.key):
                record = {**old.record, "lastSeen": self.stamp}
                self.today.jobs[job.key] = Tracked(record, read_at=old.read_at)
                return True
            if job.key in self._merged_into:
                return True
        complete_facts(job)
        gate = judge(job, self.profile)
        if gate.result == "skip":
            self.today.skips[job.key] = Skip(job, gate, read=False)
            return True
        return False

    async def read_again(self) -> None:
        """Once a day, the own page of every open job whose board's list leaves the text out.

        That is where a new closing date, new wording or a closed job shows. Jobs that were
        never read, because a run was short of time, go first.
        """
        waiting: list[Job] = []
        for key, old in self.state.open.items():
            board, job_id = key_parts(key)
            system, name = board.split(":", 1)
            if system not in LISTS_WITHOUT_TEXT or not self.is_stale(key, old):
                continue
            if self.today.jobs.get(key, old).read_at != old.read_at:
                continue  # Its board was read in full just now, and the job with it.
            record = old.record
            job = Job(system, name, job_id, record["company"], record["title"], record["applyUrl"])
            job.posted_at = parse_moment(record["postedAt"])
            job.locations = list(record["locations"]) if not old.read_at else []
            waiting.append(job)
        never = [job for job in waiting if not self.state.open[job.key].read_at]
        again = [job for job in waiting if self.state.open[job.key].read_at]
        again.sort(key=lambda job: self.state.open[job.key].read_at)
        await self.read_each(never)
        await self.read_each(again, newest_first=False)

    def is_stale(self, key: str, job: Tracked) -> bool:
        if job.misses:
            return True
        # Spread over eight hours, so that jobs found together are not all read again together.
        jitter = timedelta(minutes=zlib.crc32(key.encode()) % 480)
        return self._is_older(job.read_at, ONCE_A_DAY + jitter)

    async def read_each(self, jobs: list[Job], *, newest_first: bool = True) -> None:
        """Read the pages of single jobs, for as long as the run has time."""
        lanes: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(READS_AT_ONCE))

        async def one(job: Job) -> None:
            async with lanes[job.system]:
                try:
                    async with asyncio.timeout_at(self.clock.ends_at):
                        await ADAPTERS[job.system].read(job, self.http)
                    self.today.pages_read[job.system] += 1
                except TimeoutError:
                    pass  # It stays unread, and the next run reads it first.
                except NotFound:
                    self.today.jobs.pop(job.key, None)
                    self.today.gone.add(job.key)
                    return
                except (FetchError, KeyError, TypeError, IndexError) as error:
                    self.today.problems[job.key] = f"page not read: {error}"[:200]
                self.settle(job)

        if newest_first:
            jobs = sorted(jobs, key=lambda job: iso(job.posted_at) or "", reverse=True)
        await asyncio.gather(*map(one, jobs))

    def settle(self, job: Job) -> None:
        """The final word on a job for this run."""
        if job.text is None and job.key in self.state.open:
            return  # Reading it again did not work. What was known before still stands.
        complete_facts(job)
        job.gate = judge(job, self.profile)
        if job.gate.result == "skip":
            self.today.skips[job.key] = Skip(job, job.gate)
            self.today.jobs.pop(job.key, None)
            return
        if job.board_key in self.today.first_answers:
            job.flag("backlog")
        read_at = self.stamp if job.text is not None else ""
        self.today.jobs[job.key] = Tracked(job.record(self.stamp, self.stamp), read_at=read_at)
        if job.text:
            self.today.texts[job.key] = job.text

    # --- Other sources ------------------------------------------------------------------------

    async def read_hackernews(self) -> None:
        try:
            thread = await hackernews.find_thread(self.http)
            if thread is None:
                self.today.problems["hn"] = "no hiring thread found"
                return
            ref = BoardRef(hackernews.SYSTEM, str(thread["id"]))
            known = {} if not self.same_rules else {**self.state.open, **self.state.skipped}
            async with asyncio.timeout_at(self.clock.ends_at):
                jobs = await hackernews.read_new_ads(self.http, thread, known)
        except (FetchError, KeyError, TypeError, TimeoutError) as error:
            self.today.problems["hn"] = str(error)
            return
        self.today.results[ref.key] = BoardResult(ref, "answered")
        if not any(key_parts(key)[0] == ref.key for key in known):
            self.today.first_answers.add(ref.key)
        for number in thread.get("kids") or []:
            key = f"{ref.key}:{number}"
            if gate := self.state.skipped.get(key):
                stub = Job(ref.system, ref.board, str(number), "", "", "")
                self.today.skips[key] = Skip(stub, Gate("skip", gate.removeprefix(READ)))
            elif old := self.state.open.get(key):
                self.today.jobs[key] = Tracked({**old.record, "lastSeen": self.stamp})
        for job in jobs:
            self.settle(job)

    def take_rows(self, rows: Iterable[Row]) -> tuple[list[Job], list[Job]]:
        """Jobs from the public lists that no board brought in, and that have to be read:
        first those on a board whose search overlooked them, then those on other sites."""
        for key in (*self.state.open, *self.state.skipped):
            board, job_id = key_parts(key)
            self.today.ids.setdefault((board.split(":", 1)[0], job_id), key)
        for name in (*SIMPLIFY, "intl"):
            ref = BoardRef("list", name)
            if f"list:{name}" not in self.today.problems:
                self.today.results[ref.key] = BoardResult(ref, "answered")
                if not any(key_parts(key)[0] == ref.key for key in self.state.open):
                    self.today.first_answers.add(ref.key)

        pages: list[Job] = []
        links: list[Job] = []
        urls: set[str] = set()
        for row in rows:
            address = row.url.split("?")[0].rstrip("/") if "jid=" not in row.url else row.url
            if not row.active or address in urls:
                continue
            urls.add(address)
            link = locate(row.url)
            if link and self._on_a_board(link):
                if (link.system, link.job_id) in self.today.ids:
                    self.today.replaced.add(row.to_job().key)
                continue
            job = self._from_link(link, row) or row.to_job()
            if link and link.board and job.system != Workday.system:
                # Its board does not answer, and its page is on the same system. The list's own
                # words are all there is, and they are enough to pass as unclear.
                if not self.take(job):
                    self.settle(job)
                continue
            old = self.state.open.get(job.key)
            untold = old is not None and not old.record["textHash"] and self.is_stale(job.key, old)
            if not self.take(job) or untold:
                (links if job.system == Workday.system else pages).append(job)
        return links, pages

    def _on_a_board(self, link: Link) -> bool:
        """True when a board already answers for this link, whether it still has the job or not."""
        if (link.system, link.job_id) in self.today.ids:
            return True
        board = self._by_lower.get(f"{link.system}:{link.board}".lower())
        if board is None or self._is_older(board.last_answered, TRUSTED_FOR):
            return False
        result = self.today.results.get(board.key)
        # A search can overlook a job, so for those boards the link is followed.
        return not (result and result.spoke and not result.listing.complete)

    def _from_link(self, link: Link | None, row: Row) -> Job | None:
        if link is None or link.system != Workday.system:
            return None
        board = self._by_lower.get(f"{link.system}:{link.board}".lower())
        if board is None or self._is_older(board.last_answered, TRUSTED_FOR):
            return None
        return job_from_link(BoardRef(board.system, board.board, board.name), row.url, row.title)

    async def read_pages(self, jobs: list[Job]) -> None:
        lane = asyncio.Semaphore(60)

        async def one(job: Job) -> None:
            async with lane:
                try:
                    async with asyncio.timeout_at(self.clock.ends_at):
                        self.today.pages_read["page"] += await self.pages.read(job)
                except TimeoutError:
                    return self.settle(job)
                except NotFound:
                    self.today.jobs.pop(job.key, None)
                    self.today.gone.add(job.key)
                    return
                except FetchError as error:
                    self.today.problems[job.key] = f"page not read: {error}"[:200]
                self.settle(job)
                if job.key in self.today.jobs:
                    # Pages without a description are tried again tomorrow, not on every run.
                    self.today.jobs[job.key].read_at = self.stamp

        await asyncio.gather(*map(one, jobs))

    # --- The end ------------------------------------------------------------------------------

    def conclude(self) -> Changes:
        today = self.today
        jobs, merged = merge_copies(today.jobs, self.state.open)
        changes = compare(
            self.state.open,
            jobs,
            absent={key: self._seen(key) for key in self.state.open if key not in jobs},
            skipped=today.skips.keys(),
            merged=merged | today.replaced,
            now=self.stamp,
        )
        fresh = {
            key
            for key, result in today.results.items()
            if result.status in ("answered", "empty", "dead") and result.listing.complete
        }
        remembered = {
            key: gate
            for key, gate in self.state.skipped.items()
            if key_parts(key)[0] not in fresh and key not in changes.open
        }
        self.new_skips = [
            skip
            for key, skip in today.skips.items()
            if self.state.skipped.get(key, "").removeprefix(READ) != skip.gate.name
        ]
        self.state.skipped = remembered | {
            key: f"{READ if skip.read else ''}{skip.gate.name}" for key, skip in today.skips.items()
        }
        self.state.open = changes.open
        self.state.fingerprint = rules_fingerprint(self.profile)
        return changes

    def _seen(self, key: str) -> Seen:
        if key in self.today.gone:
            return Seen.ABSENT
        result = self.today.results.get(key_parts(key)[0])
        # A list that was read in part leaves out jobs that are still open.
        if result is None or not result.spoke or not (result.listing.complete):
            return Seen.SILENT
        return Seen.UNCHANGED if result.status == "unchanged" else Seen.ABSENT


def complete_facts(job: Job) -> None:
    """Fill in what the source left out, from the title and the text."""
    job.title = " ".join(job.title.split())
    job.type = facts.type_of(job)
    job.level = facts.level_of(job)
    if job.text:
        job.pay = job.pay or facts.pay_in(job.text)
        job.deadline = job.deadline or facts.deadline_in(job.text)
    if job.type == "Intern":
        for term in facts.terms_in(f"{job.title} {job.kind_hint}"):
            if f"term:{term}" not in job.source_flags:
                job.source_flags.append(f"term:{term}")
