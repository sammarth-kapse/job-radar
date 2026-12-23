"""Command line: `job-radar run` reads everything once and writes the data files."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from job_radar import REPO_URL
from job_radar.crawl import Clock
from job_radar.http import Fetcher, SharedPace, new_client
from job_radar.models import Record
from job_radar.pipeline import Pipeline
from job_radar.profile import Profile, ProfileError, load_profile
from job_radar.publish import GitError, fetch_branch, health_record, push_branch, write_run
from job_radar.state import load_state, save_state


async def run_once(folder: Path, profile: Profile, minutes: float) -> Record:
    """One run on the data in `folder`: it is read as the last run and replaced by this one."""
    started = time.monotonic()
    state = load_state(folder)
    async with new_client() as client:
        clock = Clock.minutes(minutes)
        http = Fetcher(client, shared={"myworkdayjobs.com": SharedPace(3.0, 0.5, 8.0)})
        run = Pipeline(profile, state, http, clock, datetime.now(UTC))
        changes = await run.run()
    health = health_record(run, changes, time.monotonic() - started)
    write_run(folder, run, changes, health)
    save_state(folder, state)
    return health


def run_command(args: argparse.Namespace) -> int:
    profile = load_profile(args.profile)
    if not args.push:
        summary(asyncio.run(run_once(args.data, profile, args.minutes)))
        return 0
    folder = Path(tempfile.mkdtemp(prefix="job-radar-"))
    try:
        came_from = fetch_branch(folder, args.remote, args.branch)
        health = asyncio.run(run_once(folder, profile, args.minutes))
        summary(health)
        push_branch(folder, args.remote, args.branch, came_from, f"Data of {health['startedAt']}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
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
    print(f"  shared pace: {health['sharedPace']}  requests: {sum(health['requests'].values())}")
    if health["stoppedHosts"]:
        print("  hosts that refused: " + ", ".join(health["stoppedHosts"]))


def main() -> None:
    parser = argparse.ArgumentParser(prog="job-radar", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="read every source once and write the data files")
    runner.add_argument("--profile", type=Path, help="TOML file (default: $JOB_RADAR_PROFILE)")
    runner.add_argument("--data", type=Path, default=Path("data"), help="folder for the files")
    runner.add_argument("--minutes", type=float, default=17.0, help="time budget")
    runner.add_argument("--push", action="store_true", help="publish to a branch, not a folder")
    runner.add_argument("--remote", default=REPO_URL, help="repository that holds the branch")
    runner.add_argument("--branch", default="data", help="branch that --push replaces")
    args = parser.parse_args()
    try:
        sys.exit(run_command(args))
    except (ProfileError, GitError) as error:
        sys.exit(f"job-radar: {error}")
