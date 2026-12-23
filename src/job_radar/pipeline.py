"""One run: read every source, judge what came back, and compare it with the last run."""

from __future__ import annotations

import asyncio
import zlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from job_radar import facts, gates, places
from job_radar.adapters import ADAPTERS, Ask, BoardRef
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

RUNS_PER_DAY = 12
ONCE_A_DAY = timedelta(hours=20)
READS_AT_ONCE = 4
LISTING_GATES = {"title_family", "location", "level"}


@dataclass(slots=True)
class Skip:
    job: Job
    gate: Gate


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


def rules_fingerprint(profile: Profile) -> str:
    """Of the profile and of the code that applies it."""
    source = b"".join(Path(str(module.__file__)).read_bytes() for module in (facts, gates, places))
    return f"{profile.fingerprint}-{zlib.crc32(source):08x}"


class Pipeline:
    def __init__(
        self, profile: Profile, state: State, http: Fetcher, clock: Clock, now: datetime
    ) -> None:
        self.profile = profile
        self.state = state
        self.http = http
        self.clock = clock
        self.now = now
        self.stamp = iso(now) or ""
        self.today = Today()
        self.pages = PageReader(http)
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
            tasks.create_task(self.read_hackernews())
        await self.read_rows(rows)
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

        The rest is spread by age: each run takes the ones that waited longest. A dropped run
        then only delays them, where fixed time slots would lose a day.
        """
        always = {key.lower() for key in self.profile.always}
        wanted = {company_key(name) for name in self.profile.companies}

        def is_priority(board: BoardState) -> bool:
            named = board.key.lower() in always or company_key(board.name) in wanted
            return (board.active > 0 or named) and board.status != "dead"

        priority = [board for board in self.state.boards.values() if is_priority(board)]
        rest = [board for board in self.state.boards.values() if not is_priority(board)]
        waiting = sorted(
            (board for board in rest if self._is_older(board.last_tried, ONCE_A_DAY)),
            key=lambda board: board.last_tried,
        )
        never_tried = sum(not board.last_tried for board in waiting)
        share = max(never_tried, -(-len(rest) // (RUNS_PER_DAY - 2)))
        return sorted(priority, key=lambda board: board.last_tried) + waiting[:share]

    def _is_older(self, stamp: str, age: timedelta) -> bool:
        moment = parse_moment(stamp)
        return moment is None or self.now - moment >= age

    # --- Company boards -----------------------------------------------------------------------

    async def read_board(self, board: BoardState) -> None:
        ref = BoardRef(board.system, board.board, board.name)
        if self.clock.expired:
            self.today.results[ref.key] = BoardResult(ref, "not_reached")
            return
        ask = Ask(self.http, board.etag or None, self.worth_reading, self.profile.searches)
        result = await read_board(ref, ask)
        self.today.results[ref.key] = result
        if result.spoke and not board.last_answered:
            self.today.first_answers.add(ref.key)
        board.status, board.problem, board.last_tried = result.status, result.problem, self.stamp
        if not result.spoke:
            return
        board.last_answered = self.stamp
        if result.status == "unchanged":
            return
        board.etag, board.jobs = result.listing.etag or "", len(result.listing.jobs)
        unread = [job for job in result.listing.jobs if not self.take(job)]
        if not result.listing.complete:
            unread += self.missing_from_search(result)
        await self.read_each(unread)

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
            old_gate = self.state.skipped.get(job.key)
            if old_gate and old_gate not in LISTING_GATES:
                self.today.skips[job.key] = Skip(job, Gate("skip", old_gate))
                return True
            if self.carry_over(job.key):
                return True
        complete_facts(job)
        gate = judge(job, self.profile)
        if gate.result == "skip":
            self.today.skips[job.key] = Skip(job, gate)
            return True
        return False

    def carry_over(self, key: str) -> bool:
        """Keep a job as it was read less than a day ago."""
        main = self._merged_into.get(key, key)
        old = self.state.open.get(main)
        # Spread over eight hours, so that jobs found together are not all read again together.
        jitter = timedelta(minutes=zlib.crc32(main.encode()) % 480)
        if old is None or self._is_older(old.read_at, ONCE_A_DAY + jitter):
            return False
        if main == key:
            record = {**old.record, "lastSeen": self.stamp}
            self.today.jobs[key] = Tracked(record, read_at=old.read_at)
        return True

    def missing_from_search(self, result: BoardResult) -> list[Job]:
        """Open jobs that a search did not return. Their own pages know whether they closed."""
        listed = {job.key for job in result.listing.jobs}
        return [
            Job(
                system=result.ref.system,
                board=result.ref.board,
                job_id=key_parts(key)[1],
                company=old.record["company"],
                title=old.record["title"],
                apply_url=old.record["applyUrl"],
            )
            for key, old in self.state.open.items()
            if key_parts(key)[0] == result.ref.key and key not in listed
        ]

    async def read_each(self, jobs: list[Job]) -> None:
        """Read the pages of single jobs, newest first, for as long as the run has time."""
        lane = asyncio.Semaphore(READS_AT_ONCE)

        async def one(job: Job) -> None:
            async with lane:
                try:
                    if not self.clock.expired:
                        await ADAPTERS[job.system].read(job, self.http)
                        self.today.pages_read[job.system] += 1
                except NotFound:
                    return  # Taken down between the list and now: the same as not listed.
                except (FetchError, KeyError, TypeError, IndexError) as error:
                    self.today.problems[job.key] = f"page not read: {error}"[:200]
                self.settle(job)

        newest_first = sorted(jobs, key=lambda job: iso(job.posted_at) or "", reverse=True)
        await asyncio.gather(*map(one, newest_first))

    def settle(self, job: Job) -> None:
        """The final word on a job for this run."""
        if job.text is None and (old := self.state.open.get(job.key)):
            # Reading it again failed. What was known before is still the best answer.
            self.today.jobs[job.key] = Tracked(
                {**old.record, "lastSeen": self.stamp}, read_at=old.read_at
            )
            return
        complete_facts(job)
        job.gate = judge(job, self.profile)
        if job.gate.result == "skip":
            self.today.skips[job.key] = Skip(job, job.gate)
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
            jobs = await hackernews.read_new_ads(self.http, thread, known)
        except (FetchError, KeyError, TypeError) as error:
            self.today.problems["hn"] = str(error)
            return
        self.today.results[ref.key] = BoardResult(ref, "answered")
        if not any(key_parts(key)[0] == ref.key for key in known):
            self.today.first_answers.add(ref.key)
        for number in thread.get("kids") or []:
            key = f"{ref.key}:{number}"
            if gate := self.state.skipped.get(key):
                stub = Job(ref.system, ref.board, str(number), "", "", "")
                self.today.skips[key] = Skip(stub, Gate("skip", gate))
            elif old := self.state.open.get(key):
                self.today.jobs[key] = Tracked({**old.record, "lastSeen": self.stamp})
        for job in jobs:
            self.settle(job)

    async def read_rows(self, rows: Iterable[Row]) -> None:
        """Jobs from the public lists that no board brought in."""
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
                continue
            job = self._from_link(link, row) or row.to_job()
            if not self.take(job):
                (links if job.system == Workday.system else pages).append(job)
        await asyncio.gather(self.read_each(links), self.read_pages(pages))

    def _on_a_board(self, link: Link) -> bool:
        """True when a board already answers for this link, whether it still has the job or not."""
        if (link.system, link.job_id) in self.today.ids:
            return True
        board = self._by_lower.get(f"{link.system}:{link.board}".lower())
        if board is None or not board.last_answered:
            return False
        result = self.today.results.get(board.key)
        # A search can overlook a job, so for those boards the link is followed.
        return not (result and result.spoke and not result.listing.complete)

    def _from_link(self, link: Link | None, row: Row) -> Job | None:
        if link is None or link.system != Workday.system:
            return None
        board = self._by_lower.get(f"{link.system}:{link.board}".lower())
        if board is None or not board.last_answered:
            return None
        return job_from_link(BoardRef(board.system, board.board, board.name), row.url, row.title)

    async def read_pages(self, jobs: list[Job]) -> None:
        lane = asyncio.Semaphore(60)

        async def one(job: Job) -> None:
            async with lane:
                try:
                    if not self.clock.expired and await self.pages.read(job):
                        self.today.pages_read["page"] += 1
                except NotFound:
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
            merged=merged,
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
            if self.state.skipped.get(key) != skip.gate.name
        ]
        self.state.skipped = remembered | {k: skip.gate.name for k, skip in today.skips.items()}
        self.state.open = changes.open
        self.state.fingerprint = rules_fingerprint(self.profile)
        return changes

    def _seen(self, key: str) -> Seen:
        result = self.today.results.get(key_parts(key)[0])
        if result is None or not result.spoke:
            return Seen.SILENT
        return Seen.UNCHANGED if result.status == "unchanged" else Seen.ABSENT


def complete_facts(job: Job) -> None:
    """Fill in what the source left out, from the title and the text."""
    job.type = facts.type_of(job)
    job.level = facts.level_of(job)
    if job.text:
        job.pay = job.pay or facts.pay_in(job.text)
        job.deadline = job.deadline or facts.deadline_in(job.text)
    if job.type == "Intern":
        for term in facts.terms_in(f"{job.title} {job.kind_hint}"):
            if f"term:{term}" not in job.source_flags:
                job.source_flags.append(f"term:{term}")
