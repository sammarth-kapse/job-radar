from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

import pytest

from job_radar.publish import drop_old, fetch_branch, git, push_branch, write_parts


def test_the_branch_is_always_one_commit(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    git("init", "--quiet", "--bare", str(remote))
    for number in range(3):
        folder = tmp_path / f"run{number}"
        came_from = fetch_branch(folder, str(remote), "data")
        assert bool(came_from) == (number > 0)
        with (folder / "log.txt").open("a") as file:
            file.write(f"{number}\n")
        push_branch(folder, str(remote), "data", came_from, "Data")
    assert git("rev-list", "--count", "data", cwd=remote) == "1"
    assert git("show", "data:log.txt", cwd=remote) == "0\n1\n2"


def test_two_runs_at_once_do_not_overwrite_each_other(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    git("init", "--quiet", "--bare", str(remote))
    folders = [tmp_path / "one", tmp_path / "two"]
    seeds = [fetch_branch(folder, str(remote), "data") for folder in folders]
    for folder in folders:
        (folder / "who.txt").write_text(folder.name)
    push_branch(folders[0], str(remote), "data", seeds[0], "Data")
    with pytest.raises(subprocess.CalledProcessError):
        push_branch(folders[1], str(remote), "data", seeds[1], "Data")
    assert git("show", "data:who.txt", cwd=remote) == "one"


def test_big_files_are_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("job_radar.publish.FILE_LIMIT", 25)
    write_parts(tmp_path / "x", ({"n": number} for number in range(5)))
    assert [path.name for path in sorted(tmp_path.iterdir())] == [
        "x-1.jsonl",
        "x-2.jsonl",
        "x-3.jsonl",
    ]
    write_parts(tmp_path / "none", iter(()))
    assert not list(tmp_path.glob("none*"))


def test_old_files_go(tmp_path: Path) -> None:
    for name in ("2026-12-08T0837Z.jsonl", "2026-12-09T0837Z-backlog-1.jsonl"):
        (tmp_path / name).write_text("{}\n")
    drop_old(tmp_path, date(2026, 12, 9))
    assert [path.name for path in tmp_path.iterdir()] == ["2026-12-09T0837Z-backlog-1.jsonl"]
