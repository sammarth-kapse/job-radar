"""Command line: `job-radar run`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from job_radar.adapters import ADAPTERS, BoardRef
from job_radar.crawl import Clock, crawl
from job_radar.http import Fetcher, new_client
from job_radar.models import Record
from job_radar.sources.lists import SIMPLIFY, Row, boards_in, parse_simplify


async def run(out: Path, minutes: float) -> int:
    started = time.monotonic()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    async with new_client() as client:
        http = Fetcher(client)
        rows: list[Row] = []
        for name, url in SIMPLIFY.items():
            rows += parse_simplify(name, (await http.get(url)).json())
        boards = [b for b in boards_in(rows) if b.active and b.system in ADAPTERS]
        refs = [BoardRef(b.system, b.board, b.name) for b in boards]
        results = await crawl(refs, http, Clock.minutes(minutes))

    jobs = sorted((job for r in results for job in r.listing.jobs), key=lambda job: job.key)
    write_lines(out / "open.jsonl", (job.record(now, now) for job in jobs))
    statuses = Counter(result.status for result in results)
    print(f"boards: {dict(statuses)}  jobs: {len(jobs)}  seconds: {time.monotonic() - started:.0f}")
    for result in results:
        if not result.spoke or result.status == "dead":
            print(f"  {result.ref.key}: {result.status} ({result.problem})")
    for job in jobs[:: max(1, len(jobs) // 12)]:
        print(f"  {job.company} | {job.title} | {'; '.join(job.locations)} | {job.posted_at}")
    return 0 if jobs else 1


def write_lines(path: Path, records: Iterable[Record]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="job-radar")
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="read the boards and write the data files")
    runner.add_argument("--out", type=Path, default=Path("data"))
    runner.add_argument("--minutes", type=float, default=18.0, help="time budget")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.out, args.minutes)))
