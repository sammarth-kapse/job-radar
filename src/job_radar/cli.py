"""Reads public job boards and publishes what is new, changed and closed."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
import tempfile
import time
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path

from job_radar import REPO_URL
from job_radar.crawl import Clock
from job_radar.http import Fetcher, new_client
from job_radar.models import Record
from job_radar.pipeline import EVERYTHING, Pipeline
from job_radar.profile import Profile, ProfileError, load_profile
from job_radar.publish import (
    GitError,
    fetch_branch,
    health_record,
    push_branch,
    write_companies,
    write_run,
)
from job_radar.sponsors import (
    FILES,
    YEARS,
    add_petitions,
    load_petitions,
    read_petitions,
    save_petitions,
)
from job_radar.state import load_state, save_state


async def run_once(
    folder: Path, profile: Profile, minutes: float, systems: Collection[str]
) -> Record:
    """One run on the data in `folder`: it is read as the last run and replaced by this one."""
    started = time.monotonic()
    state = load_state(folder)
    async with new_client() as client:
        clock = Clock.minutes(minutes)
        run = Pipeline(profile, state, Fetcher(client), clock, datetime.now(UTC), systems)
        changes = await run.run()
    health = health_record(run, changes, time.monotonic() - started)
    write_run(folder, run, changes, health)
    save_state(folder, state)
    return health


def run_command(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    if not args.push:
        summary(asyncio.run(run_once(args.data, profile, args.minutes, args.systems)))
        return 0
    folder = Path(tempfile.mkdtemp(prefix="job-radar-"))
    try:
        came_from = fetch_branch(folder, args.remote, args.branch)
        health = asyncio.run(run_once(folder, profile, args.minutes, args.systems))
        summary(health)
        push_branch(folder, args.remote, args.branch, came_from, f"Data of {health['startedAt']}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return 0


async def download_petitions() -> list[str]:
    async with new_client() as client:
        http = Fetcher(client)
        replies = [await http.get(FILES.format(year=year)) for year in YEARS]
    return [reply.body.decode("utf-8-sig") for reply in replies]


def companies_command(args: argparse.Namespace) -> int:
    """Rare: only when USCIS has a new year. The runs in between use what is stored."""
    folder = Path(tempfile.mkdtemp(prefix="job-radar-")) if args.push else args.data
    came_from = fetch_branch(folder, args.remote, args.branch) if args.push else ""
    store = load_petitions(folder)
    texts = [path.read_text(encoding="utf-8-sig") for path in args.csv]
    for text in texts or asyncio.run(download_petitions()):
        add_petitions(store, read_petitions(text))
    save_petitions(folder, store)
    write_companies(folder)
    print(f"companies with petitions: {len(store)}")
    if args.push:
        push_branch(folder, args.remote, args.branch, came_from, "Company history")
    return 0


def summary(health: Record) -> None:
    """Counts only. The log of a scheduled run is public."""
    counts = health["counts"]
    print(f"{health['startedAt']}  {health['seconds']} s")
    print("  " + "  ".join(f"{k} {v}" for k, v in counts.items() if not isinstance(v, dict)))
    for system, facts in health["systems"].items():
        print(f"  {system}: " + "  ".join(f"{key} {value}" for key, value in facts.items()))
    active = {k: v for k, v in health["activeBoards"].items() if k != "withoutJobs"}
    print("  active boards: " + "  ".join(f"{key} {value}" for key, value in active.items()))
    print(f"  requests: {sum(health['requests'].values())}")
    if health["stoppedHosts"]:
        print("  hosts that refused: " + ", ".join(health["stoppedHosts"]))


def main() -> None:
    parser = argparse.ArgumentParser(prog="job-radar", description=__doc__)
    commands = parser.add_subparsers(required=True)

    runner = commands.add_parser("run", help="read every source once and write the data files")
    runner.add_argument("--profile", type=Path, help="TOML file (default: $JOB_RADAR_PROFILE)")
    runner.add_argument("--minutes", type=float, default=17.0, help="time budget")
    runner.add_argument(
        "--systems", nargs="+", choices=EVERYTHING, default=EVERYTHING, metavar="NAME",
        help="read only these; everything else stays as the last run left it",
    )  # fmt: skip
    runner.set_defaults(command=run_command)

    history = commands.add_parser("companies", help="read the petition files behind companies.json")
    history.add_argument(
        "--csv", type=Path, action="append", default=[], help="an export from the USCIS tool"
    )
    history.set_defaults(command=companies_command)

    for command in (runner, history):
        command.add_argument("--data", type=Path, default=Path("data"), help="folder of the files")
        command.add_argument("--push", action="store_true", help="publish to a branch instead")
        command.add_argument("--branch", default="data", help="branch that --push replaces")
        command.add_argument("--remote", default=REPO_URL, help="repository that holds the branch")
    args = parser.parse_args()
    try:
        sys.exit(args.command(args))
    except (ProfileError, GitError) as error:
        sys.exit(f"job-radar: {error}")
