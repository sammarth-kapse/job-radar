"""Whole runs against a small made-up internet that the tests can change between runs."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_radar.compare import Changes
from job_radar.crawl import Clock
from job_radar.http import Fetcher
from job_radar.pipeline import EVERYTHING, Pipeline
from job_radar.profile import Profile, load_profile
from job_radar.publish import health_record, write_run
from job_radar.sources.lists import parse_simplify
from job_radar.state import State, load_state, save_state

Build = Callable[..., Fetcher]
START = datetime(2026, 12, 23, 10, 37, tzinfo=UTC)
TEXT = "&lt;p&gt;Build backend services in Python.&lt;/p&gt;"


def greenhouse_job(number: int, title: str = "Software Engineer", **more: Any) -> dict[str, Any]:
    return {
        "id": number,
        "title": title,
        "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{number}",
        "location": {"name": "Austin, TX"},
        "first_published": "2026-12-20T10:00:00-05:00",
        "content": TEXT,
        **more,
    }


def list_row(url: str, title: str = "Software Engineer", active: bool = True) -> dict[str, Any]:
    return {
        "id": url[-6:],
        "company_name": "Acme",
        "title": title,
        "url": url,
        "locations": ["Austin, TX"],
        "active": active,
        "is_visible": True,
        "date_posted": 1797897600,
    }


class Internet:
    """Answers by address. A missing address is a 404, and an int is that status code."""

    def __init__(self) -> None:
        self.pages: dict[str, Any] = {
            "newgrad": [list_row("https://job-boards.greenhouse.io/acme/jobs/1")],
            "intern": [],
            "acme": {"jobs": [greenhouse_job(1), greenhouse_job(2, "Account Executive")]},
        }
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.asked.append(url)
        for part, name in [
            ("New-Grad-Positions", "newgrad"),
            ("Summer2027-Internships", "intern"),
            ("INTERN_INTL", "intl"),
            ("/boards/acme/", "acme"),
            ("bigco.wd1.myworkdayjobs.com", "bigco"),
            ("careers.example/", "careers"),
            ("workforcenow.adp.com/mascsr", "adp"),
            ("job-boards.greenhouse.io/", "hosted"),
            ("robots.txt", "robots"),
        ]:
            if part in url and not (name == "careers" and "robots" in url):
                page = self.pages.get(name, "" if name == "intl" else 404)
                break
        else:
            page = 404
        if callable(page):
            page = page(request)
        if page == "human check":
            return httpx.Response(429, headers={"cf-mitigated": "challenge"})
        if isinstance(page, int):
            return httpx.Response(page)
        body = page if isinstance(page, str) else json.dumps(page)
        return httpx.Response(200, text=body)


class Runner:
    def __init__(self, fetcher: Build, folder: Path) -> None:
        self.internet = Internet()
        self.fetcher = fetcher
        self.folder = folder
        self.now = START
        self.systems: tuple[str, ...] = EVERYTHING
        self.profile: Profile = load_profile()

    def run(self, minutes: float = 5) -> Changes:
        """One run that starts from what the last one saved, two hours later."""

        async def once(state: State) -> Changes:
            http = self.fetcher(self.internet)
            pipeline = Pipeline(
                self.profile, state, http, Clock.minutes(minutes), self.now, self.systems
            )
            changes = await pipeline.run()
            self.health = health_record(pipeline, changes, 1.0)
            write_run(self.folder, pipeline, changes, self.health)
            return changes

        state = load_state(self.folder)
        changes = asyncio.run(once(state))
        save_state(self.folder, state)
        self.now += timedelta(hours=2)
        return changes

    def lines(self, pattern: str) -> list[dict[str, Any]]:
        paths = sorted(self.folder.glob(pattern))
        return [json.loads(line) for path in paths for line in path.read_text().splitlines()]


@pytest.fixture
def runner(fetcher: Build, tmp_path: Path) -> Runner:
    return Runner(fetcher, tmp_path)


def test_the_first_run_is_backlog_and_the_next_finds_only_what_is_new(runner: Runner) -> None:
    runner.run()
    [first] = runner.lines("open.jsonl")
    assert (first["key"], first["flags"]) == ("greenhouse:acme:1", ["backlog"])
    assert [event["event"] for event in runner.lines("changes/*.jsonl")] == ["backlog"]
    [skip] = runner.lines("skipped/*.jsonl")
    assert (skip["key"], skip["gate"]) == ("greenhouse:acme:2", "title_family")

    runner.internet.pages["acme"]["jobs"].append(greenhouse_job(3, "Backend Engineer"))
    runner.run()
    [event] = runner.lines("changes/2026-12-23T1237Z.jsonl")
    assert (event["event"], event["key"]) == ("new", "greenhouse:acme:3")
    assert event["text"] == "Build backend services in Python."
    assert len(runner.lines("skipped/*.jsonl")) == 1  # Each skip is written once.


def test_a_job_closes_after_two_answers_and_not_after_failures(runner: Runner) -> None:
    runner.run()
    board = runner.internet.pages["acme"]
    runner.internet.pages["acme"] = 500
    for _ in range(3):
        assert runner.run().closed == []
    assert runner.health["activeBoards"]["withoutJobs"] == {"greenhouse:acme": "failed: HTTP 500"}

    board["jobs"].pop(0)
    runner.internet.pages["acme"] = board
    assert runner.run().closed == []
    assert [record["key"] for record in runner.run().closed] == ["greenhouse:acme:1"]


def test_a_link_to_an_unknown_careers_page_is_read_from_its_metadata(runner: Runner) -> None:
    posting = {
        "@type": "JobPosting",
        "description": "<p>Write Go services. BS required.</p>",
        "datePosted": "2026-12-19",
        "validThrough": "2099-01-31",
        "baseSalary": {
            "currency": "USD",
            "value": {"minValue": 100000, "maxValue": 120000, "unitText": "YEAR"},
        },
    }
    runner.internet.pages["newgrad"].append(list_row("https://careers.example/job/77"))
    runner.internet.pages["careers"] = (
        f'<script type="application/ld+json">{json.dumps({"@graph": [posting]})}</script>'
    )
    runner.run()
    [record] = [r for r in runner.lines("open.jsonl") if r["key"].startswith("list:")]
    assert record["deadline"] == "2099-01-31T12:00:00+00:00"
    assert (record["payMin"], record["payUnit"], record["gate"]["result"]) == (
        100000,
        "year",
        "pass",
    )

    asked = len(runner.internet.asked)
    runner.run()
    again = runner.internet.asked[asked:]
    assert not any("careers.example" in url for url in again)  # Read once a day at most.


def test_jobs_whose_number_comes_after_the_question_mark_all_arrive(runner: Runner) -> None:
    adp = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=c-1"
    one, two = f"{adp}&jobId=274361", f"{adp}&jobId=274362"
    runner.internet.pages["adp"] = "<html>Only a script, and no words about the job</html>"
    runner.internet.pages["newgrad"] = [list_row(one), list_row(two, "Data Engineer")]
    first = runner.run()
    assert [r["applyUrl"] for r in runner.lines("open.jsonl")] == [one, two]

    # Once each, however else the lists link to them, and run after run.
    again = [f"{one}&utm_source=x&ref=list", f"{adp}&lang=en_US&jobId=274362&source=LI"]
    runner.internet.pages["intern"] = [list_row(url, f"Copy {n}") for n, url in enumerate(again)]
    second = runner.run()
    assert [r["applyUrl"] for r in runner.lines("open.jsonl")] == [one, two]
    assert (len(first.new), len(second.new), len(second.closed)) == (2, 0, 0)


@pytest.mark.parametrize(
    ("one", "other", "is_same"),
    [
        ("https://a.example/jobs/7", "https://A.example/jobs/7/?utm_campaign=x&gh_src=y", True),
        ("https://a.example/job?id=7&c=1", "https://a.example/job?c=1&id=7&lang=de", True),
        ("https://a.example/ta?ShowJob=71", "https://a.example/ta?ShowJob=72", False),
        ("https://a.example/apply?role=intern", "https://a.example/apply?role=junior", False),
        ("https://a.example/jobs?gh_jid=1&src=x", "https://a.example/jobs?gh_jid=1", True),
        ("https://a.example/careers#/job/1", "https://a.example/careers#/job/2", False),
    ],
)
def test_two_links_lead_to_one_job(one: str, other: str, is_same: bool) -> None:
    [a, b] = parse_simplify("newgrad", [list_row(one), list_row(other)])
    assert (a.address == b.address) is is_same


def test_a_list_can_tell_that_a_plain_title_is_an_internship(runner: Runner) -> None:
    runner.internet.pages["intern"] = [list_row("https://job-boards.greenhouse.io/acme/jobs/1")]
    runner.run()
    [job] = runner.lines("open.jsonl")
    assert (job["key"], job["type"], job["level"]) == ("greenhouse:acme:1", "Intern", "intern")


def test_a_job_taken_off_its_board_is_open_while_its_page_is(runner: Runner) -> None:
    link = "https://job-boards.greenhouse.io/acme/jobs/7"
    runner.internet.pages["newgrad"] = [list_row(f"{link}/apply")]
    posting = {"@type": "JobPosting", "description": "Build services in Python."}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    runner.internet.pages |= {"hosted": page, "robots": ""}
    runner.run()
    [job] = [r for r in runner.lines("open.jsonl") if r["key"].startswith("list:")]
    assert (job["applyUrl"], "unlisted" in job["flags"]) == (link, True)

    runner.internet.pages["hosted"] = "<p>This job is no longer open.</p>"
    runner.now += timedelta(days=2)
    assert runner.run().closed == []
    assert len(runner.run().closed) == 1  # Here too, it takes two answers.


def test_a_job_merged_with_its_twin_is_still_on_its_board(runner: Runner) -> None:
    twin = greenhouse_job(3, location={"name": "Boston, MA"})
    runner.internet.pages["acme"]["jobs"].append(twin)
    runner.internet.pages["newgrad"].append(list_row(twin["absolute_url"]))
    runner.run()
    runner.now += timedelta(hours=2)
    runner.internet.pages["acme"] = 500  # Now the board's jobs are known only from before.
    runner.run()
    assert not any("job-boards.greenhouse.io" in url for url in runner.internet.asked)
    assert [record["key"][:11] for record in runner.lines("open.jsonl")] == ["greenhouse:"]


def test_a_job_that_neither_its_board_nor_its_page_has_is_asked_for_once(runner: Runner) -> None:
    link = "https://job-boards.greenhouse.io/acme/jobs/7"
    runner.internet.pages["newgrad"] = [list_row(link)]
    for _ in range(3):
        runner.run()
    assert runner.internet.asked.count(link) == 1
    [skip] = [r for r in runner.lines("skipped/*.jsonl") if r["key"].startswith("list:")]
    assert skip["gate"] == "closed"


def test_a_site_that_never_describes_its_jobs_is_not_asked_for_all_of_them(runner: Runner) -> None:
    links = [f"https://careers.example/job/{number}" for number in range(100, 112)]
    runner.internet.pages["newgrad"] += [list_row(link) for link in links]
    runner.internet.pages["careers"] = "<p>Please turn on JavaScript.</p>"
    runner.run()
    assert sum("careers.example/job/" in url for url in runner.internet.asked) == 5
    assert sum(r["key"].startswith("list:") for r in runner.lines("open.jsonl")) == 12


def test_jobs_that_new_rules_let_through_are_news_only_when_fresh(runner: Runner) -> None:
    today = greenhouse_job(3, "Executive Editor", first_published="2026-12-23T04:00:00-05:00")
    runner.internet.pages["acme"]["jobs"].append(today)
    runner.run()
    titles = replace(runner.profile.titles, want=re.compile("executive", re.I))
    runner.profile = replace(runner.profile, titles=titles, fingerprint="other")
    runner.run()
    events = {e["key"][-1]: e["event"] for e in runner.lines("changes/*T1237Z*.jsonl")}
    assert (events["2"], events["3"]) == ("backlog", "new")


def test_robots_txt_is_respected_and_the_job_still_passes(runner: Runner) -> None:
    runner.internet.pages["newgrad"].append(list_row("https://careers.example/job/77"))
    runner.internet.pages["robots"] = "User-agent: *\nDisallow: /job/"
    runner.run()
    assert "https://careers.example/job/77" not in runner.internet.asked
    [record] = [r for r in runner.lines("open.jsonl") if r["key"].startswith("list:")]
    assert "text_missing" in record["flags"]


def test_a_list_row_whose_board_no_longer_has_the_job_is_stale(runner: Runner) -> None:
    runner.internet.pages["newgrad"].append(
        list_row("https://job-boards.greenhouse.io/acme/jobs/999")
    )
    runner.run()
    assert [record["key"] for record in runner.lines("open.jsonl")] == ["greenhouse:acme:1"]


def test_without_time_nothing_is_lost(runner: Runner) -> None:
    runner.run()
    assert runner.run(minutes=0).closed == []
    assert len(runner.lines("open.jsonl")) == 1
    assert runner.health["systems"]["greenhouse"]["not_reached"] == 1


def test_a_dead_board_is_asked_once_a_day(runner: Runner) -> None:
    runner.run()
    runner.internet.pages["acme"] = 404
    runner.run()
    assert runner.health["activeBoards"]["dead"] == 1
    asked = len(runner.internet.asked)
    for _ in range(9):
        runner.run()
    assert not any("/boards/acme/" in url for url in runner.internet.asked[asked:])
    runner.run()
    assert any("/boards/acme/" in url for url in runner.internet.asked[asked:])


class BigCo:
    """A Workday board: a list without text, and one page per job."""

    def __init__(self, *numbers: int) -> None:
        self.numbers = list(numbers)
        self.long_text = ""

    def __call__(self, request: httpx.Request) -> Any:
        if request.method == "POST":
            offset = json.loads(request.content)["offset"]
            page = self.numbers[offset : offset + 20]
            return {"total": len(self.numbers), "jobPostings": [self.item(n) for n in page]}
        number = int(str(request.url).rsplit("_R", 1)[1])
        if number not in self.numbers:
            return 404
        return {
            "jobPostingInfo": {
                "title": self.item(number)["title"],
                "jobDescription": f"<p>{self.long_text or f'Team {number} writes Go.'}</p>",
                "location": "Austin, TX",
                "startDate": "2026-12-20",
                "canApply": True,
            }
        }

    @staticmethod
    def item(number: int) -> dict[str, Any]:
        return {
            "title": "Software Engineer",
            "externalPath": f"/job/Austin-TX/Software-Engineer_R{number}",
            "locationsText": "Austin, TX",
            "postedOn": "Posted 3 Days Ago",
        }


def test_workday_news_costs_one_call_per_new_job_and_closing_shows_on_its_page(
    runner: Runner,
) -> None:
    link = "https://bigco.wd1.myworkdayjobs.com/Careers/job/Austin-TX/Software-Engineer_R1"
    runner.internet.pages["newgrad"] = [list_row(link)]
    board = BigCo(1, 2)
    runner.internet.pages["bigco"] = board
    runner.run()
    assert len(runner.lines("open.jsonl")) == 2

    board.numbers.insert(0, 3)
    asked = len(runner.internet.asked)
    [new] = runner.run().new
    assert new["key"] == "workday:bigco.wd1/Careers:R3"
    assert sum("bigco" in url for url in runner.internet.asked[asked:]) == 2  # List, and R3.

    # R2 is taken down. Lists read in part prove nothing, so its own page has to say so, and
    # that page is read about once a day.
    board.numbers.remove(2)
    closed = [record["key"] for _ in range(20) for record in runner.run().closed]
    assert closed == ["workday:bigco.wd1/Careers:R2"]


def test_jobs_that_there_was_no_time_to_read_are_read_next_time(runner: Runner) -> None:
    link = "https://bigco.wd1.myworkdayjobs.com/Careers/job/Austin-TX/Software-Engineer_R1"
    runner.internet.pages["newgrad"] = [list_row(link)]
    runner.internet.pages["bigco"] = BigCo(1)
    runner.run()
    state = load_state(runner.folder)
    state.open["workday:bigco.wd1/Careers:R1"].read_at = ""
    save_state(runner.folder, state)
    asked = len(runner.internet.asked)
    runner.run()
    assert any(url.endswith("_R1") for url in runner.internet.asked[asked:])


BIGCO_LINK = "https://bigco.wd1.myworkdayjobs.com/Careers/job/Austin-TX/Software-Engineer_R1"


def test_a_board_that_asks_for_a_human_is_left_alone_and_its_listed_jobs_still_pass(
    runner: Runner,
) -> None:
    runner.internet.pages["newgrad"] = [list_row(BIGCO_LINK)]
    runner.internet.pages["bigco"] = "human check"
    runner.run()
    assert runner.health["activeBoards"]["withoutJobs"] == {
        "workday:bigco.wd1/Careers": "refused: asked for a human check"
    }
    [record] = runner.lines("open.jsonl")
    assert (record["key"], record["applyUrl"]) == (f"list:newgrad:{BIGCO_LINK[-6:]}", BIGCO_LINK)
    assert "text_missing" in record["flags"]

    def times_asked() -> int:
        return sum("bigco" in url for url in runner.internet.asked)

    assert times_asked() == 1
    for _ in range(11):
        runner.run()
    assert times_asked() == 1  # A day of rest.
    runner.run()
    assert times_asked() == 2  # Refused again, so now two days.
    for _ in range(23):
        runner.run()
    assert times_asked() == 2


def test_a_listed_job_is_replaced_and_not_closed_when_its_board_answers(runner: Runner) -> None:
    runner.internet.pages["newgrad"] = [list_row(BIGCO_LINK)]
    runner.internet.pages["bigco"] = "human check"
    runner.run()
    runner.internet.pages["bigco"] = BigCo(1)
    closed = [record for _ in range(16) for record in runner.run().closed]
    assert closed == []
    assert [r["key"] for r in runner.lines("open.jsonl")] == ["workday:bigco.wd1/Careers:R1"]


def test_new_rules_do_not_close_jobs_whose_page_could_not_be_read_again(runner: Runner) -> None:
    runner.internet.pages["newgrad"] = [list_row(BIGCO_LINK)]
    board = BigCo(1, 2)
    runner.internet.pages["bigco"] = board
    runner.run()
    before = {record["key"]: record["textHash"] for record in runner.lines("open.jsonl")}

    def broken(request: httpx.Request) -> Any:
        return {} if "/job/" in str(request.url) else board(request)

    runner.internet.pages["bigco"] = broken
    for fingerprint in ("second", "third", "fourth"):
        runner.profile = replace(runner.profile, fingerprint=fingerprint)
        runner.now += timedelta(days=1)  # Once a day the board is listed to the end.
        changes = runner.run()
        assert (changes.closed, changes.new) == ([], [])
    assert {r["key"]: r["textHash"] for r in runner.lines("open.jsonl")} == before


def test_a_page_that_ruled_its_job_out_is_not_read_again(runner: Runner) -> None:
    """The title "Data Engineer" is vague, and the text of this one is not about programming."""
    runner.internet.pages["newgrad"] = [list_row(BIGCO_LINK)]
    board = BigCo(1)
    board.item = lambda number: {**BigCo.item(number), "title": "Data Engineer"}  # type: ignore[method-assign]
    board.long_text = "We make reports in Excel. " * 60
    runner.internet.pages["bigco"] = board
    runner.run()
    [skip] = runner.lines("skipped/*.jsonl")
    assert skip["gate"] == "title_family"
    asked = len(runner.internet.asked)
    runner.run()
    assert not any(url.endswith("_R1") for url in runner.internet.asked[asked:])


def test_reading_some_systems_leaves_the_others_as_they_were(runner: Runner) -> None:
    runner.run()
    runner.systems = ("workday",)
    for _ in range(3):
        assert runner.run().closed == []
    assert [record["key"] for record in runner.lines("open.jsonl")] == ["greenhouse:acme:1"]


def test_a_run_stops_at_its_time_limit_even_when_a_host_hangs(
    fetcher: Build, tmp_path: Path
) -> None:
    runner = Runner(fetcher, tmp_path)
    runner.run()
    internet = runner.internet

    async def hangs(request: httpx.Request) -> httpx.Response:
        if "/boards/acme/" in str(request.url):
            await asyncio.sleep(60)
        return internet(request)

    runner.internet = hangs  # type: ignore[assignment]
    assert runner.run(minutes=0.01).closed == []
    assert runner.health["systems"]["greenhouse"]["not_reached"] == 1
