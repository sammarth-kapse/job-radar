"""Writes the files that readers use, and pushes them as a branch with a single commit."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

from job_radar.compare import Changes
from job_radar.models import Record
from job_radar.pipeline import Pipeline, Skip
from job_radar.sponsors import company_history, load_petitions
from job_radar.state import BoardState

KEEP_DAYS = 14
TEXT_LIMIT = 20_000
FILE_LIMIT = 45_000_000  # GitHub warns above 50 MB and refuses above 100 MB.
AUTHOR = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")


def write_run(folder: Path, run: Pipeline, changes: Changes, health: Record) -> None:
    stamp = run.now.strftime("%Y-%m-%dT%H%MZ")
    everything = sorted((job.record for job in changes.open.values()), key=lambda r: str(r["key"]))
    write_lines(folder / "open.jsonl", everything)
    write_lines(folder / "changes" / f"{stamp}.jsonl", events(changes, run.today.texts))
    write_parts(folder / "changes" / f"{stamp}-backlog", backlog(changes, run.today.texts))
    write_lines(
        folder / "skipped" / f"{run.now:%Y-%m-%d}.jsonl", map(skip_record, run.new_skips), add=True
    )
    (folder / "health.json").write_text(json.dumps(health, indent=1, ensure_ascii=False) + "\n")
    write_companies(folder)
    for name in ("changes", "skipped"):
        drop_old(folder / name, run.now.date() - timedelta(days=KEEP_DAYS))


def write_companies(folder: Path) -> None:
    """`companies.json`, once the petition files have been read. See `sponsors`."""
    petitions = load_petitions(folder)
    if not petitions or not (folder / "open.jsonl").exists():
        return
    with (folder / "open.jsonl").open(encoding="utf-8") as lines:
        history = company_history(map(json.loads, lines), petitions)
    body = json.dumps(history, indent=1, ensure_ascii=False)
    (folder / "companies.json").write_text(body + "\n", encoding="utf-8")


def events(changes: Changes, texts: Mapping[str, str]) -> Iterable[Record]:
    """New jobs first, because they are what a reader came for."""
    for record in changes.new:
        if "backlog" not in record["flags"]:
            yield {"event": "new", **record, "text": _text(record, texts)}
    for record, fields in changes.changed:
        yield {"event": "changed", "changed": fields, **record, "text": _text(record, texts)}
    for record in changes.closed:
        yield {"event": "closed", **record}
    for record in changes.dropped:
        yield {"event": "dropped", **record}


def backlog(changes: Changes, texts: Mapping[str, str]) -> Iterable[Record]:
    """Jobs that were open before we first looked. They get files of their own: the first run
    finds thousands, and none of them is news."""
    for record in changes.new:
        if "backlog" in record["flags"]:
            yield {"event": "backlog", **record, "text": _text(record, texts)}


def _text(record: Record, texts: Mapping[str, str]) -> str | None:
    text = texts.get(record["key"])
    return text[:TEXT_LIMIT] if text else None


def skip_record(skip: Skip) -> Record:
    job, gate = skip.job, skip.gate
    return {
        "key": job.key,
        "company": job.company,
        "title": job.title,
        "gate": gate.name,
        "evidence": gate.evidence,
    }


def health_record(run: Pipeline, changes: Changes, seconds: float) -> Record:
    """Enough to notice a stale run, a system that changed, or a board that went away."""
    today, state = run.today, run.state
    gates = Counter(job.record["gate"]["result"] for job in changes.open.values())
    # A guess that turned out wrong was never a board.
    active = [
        b for b in state.boards.values() if b.active and not (b.guessed and b.status == "dead")
    ]
    return {
        "startedAt": run.stamp,
        "seconds": round(seconds),
        "firstRun": not any(job.record["firstSeen"] != run.stamp for job in changes.open.values()),
        "counts": {
            "open": len(changes.open),
            **{verdict: gates[verdict] for verdict in ("pass", "unclear")},
            "new": sum("backlog" not in record["flags"] for record in changes.new),
            "backlog": sum("backlog" in record["flags"] for record in changes.new),
            "changed": len(changes.changed),
            "closed": len(changes.closed),
            "dropped": len(changes.dropped),
            "skippedToday": dict(Counter(s.gate.name for s in run.new_skips).most_common()),
        },
        "systems": {
            system: _system_health(system, run)
            for system in sorted({board.system for board in state.boards.values()})
        },
        "activeBoards": {
            "total": len(active),
            **Counter(_standing(board) for board in active),
            "withoutJobs": {b.key: _why(b) for b in active if _standing(b) != "answered"},
        },
        "sources": {
            name: ("failed" if problem else "read")
            for name, problem in _source_problems(run).items()
        },
        "problems": dict(sorted(today.problems.items())[:200]),
        "stoppedHosts": run.http.stopped_hosts,
        "sharedPace": {
            name: {"perSecond": round(pace.rate, 2), "slowdowns": pace.slowdowns}
            for name, pace in run.http.shared.items()
        },
        "requests": _requests(run.http.requests),
    }


def _system_health(system: str, run: Pipeline) -> Record:
    results = [r for r in run.today.results.values() if r.ref.system == system]
    boards = [b for b in run.state.boards.values() if b.system == system]
    return {
        "boards": len(boards),
        "tried": sum(result.status != "not_reached" for result in results),
        **Counter(result.status for result in results),
        "jobsListed": sum(board.jobs for board in boards),
        "pagesRead": run.today.pages_read[system],
        "open": sum(key.startswith(f"{system}:") for key in run.state.open),
    }


def _standing(board: BoardState) -> str:
    """What a board said when it was last asked, which may be a run or a day ago."""
    if board.status == "unchanged":
        return "answered" if board.jobs else "empty"
    return board.status or "not_reached"


def _why(board: BoardState) -> str:
    return f"{_standing(board)}: {board.problem}" if board.problem else _standing(board)


def _source_problems(run: Pipeline) -> dict[str, str]:
    names = ["list:newgrad", "list:intern", "list:intl", "hn"]
    return {name: run.today.problems.get(name, "") for name in names}


def _requests(by_host: Mapping[str, int]) -> dict[str, int]:
    """Workday gives every company a host of its own; together they are one line."""
    totals: Counter[str] = Counter()
    for host, count in by_host.items():
        totals["*.myworkdayjobs.com" if host.endswith("myworkdayjobs.com") else host] += count
    return dict(totals.most_common(25))


def write_lines(path: Path, records: Iterable[Record], *, add: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if add else "w", encoding="utf-8") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_parts(stem: Path, records: Iterable[Record]) -> None:
    """Lines spread over `stem-1.jsonl`, `stem-2.jsonl`, … so that no file gets too big."""
    part, size = 0, FILE_LIMIT
    file = None
    for record in records:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        size += len(line.encode())
        if size > FILE_LIMIT:
            part, size = part + 1, len(line.encode())
            if file:
                file.close()
            file = stem.with_name(f"{stem.name}-{part}.jsonl").open("w", encoding="utf-8")
        assert file is not None
        file.write(line)
    if file:
        file.close()


def drop_old(folder: Path, before: date) -> None:
    for path in folder.glob("*.jsonl"):
        if datetime.strptime(path.name[:10], "%Y-%m-%d").date() < before:
            path.unlink()


# --- The branch -------------------------------------------------------------------------------


class GitError(RuntimeError):
    """A git command failed. The message is what git said."""


def git(*args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode:
        raise GitError(f"git {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


def fetch_branch(folder: Path, remote: str, branch: str) -> str:
    """Put the published files in `folder`. Returns the commit they came from, if any."""
    folder.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet", cwd=folder)
    if not git("ls-remote", "--heads", remote, branch):
        return ""
    git("fetch", "--quiet", "--depth", "1", remote, branch, cwd=folder)
    git("reset", "--quiet", "--hard", "FETCH_HEAD", cwd=folder)
    return git("rev-parse", "FETCH_HEAD", cwd=folder)


def push_branch(folder: Path, remote: str, branch: str, came_from: str, message: str) -> None:
    """Replace the branch with one commit without a past, so the repository never grows.

    The lease makes the push fail when another run published in the meantime, instead of
    silently throwing that run's work away.
    """
    name, email = AUTHOR
    identity = [
        "-c",
        f"user.name={name}",
        "-c",
        f"user.email={email}",
        "-c",
        "commit.gpgsign=false",
    ]
    git("checkout", "--quiet", "--orphan", "next", cwd=folder)
    git("add", "--all", cwd=folder)
    git(*identity, "commit", "--quiet", "--message", message, cwd=folder)
    lease = f"--force-with-lease=refs/heads/{branch}:{came_from}"
    git("push", "--quiet", lease, remote, f"HEAD:refs/heads/{branch}", cwd=folder)
