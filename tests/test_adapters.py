"""Each adapter against a response recorded from the live system, shortened by hand."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from conftest import recorded
from job_radar.adapters import ADAPTERS, Ask, BoardRef, Listing
from job_radar.adapters.greenhouse import split_places
from job_radar.crawl import read_board
from job_radar.http import Fetcher
from job_radar.models import Job, Pay

Build = Callable[..., Fetcher]


def listing(ref: BoardRef, ask: Ask) -> Listing:
    return asyncio.run(ADAPTERS[ref.system].list_jobs(ref, ask))


def read(job: Job, http: Fetcher) -> Job:
    return asyncio.run(ADAPTERS[job.system].read(job, http))


def test_greenhouse(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            "https://boards-api.greenhouse.io/v1/boards/figma/jobs?content=true"
        )
        return httpx.Response(200, json=recorded("greenhouse.json"), headers={"etag": 'W/"1"'})

    found = listing(BoardRef("greenhouse", "figma"), Ask(fetcher(handler)))
    [job] = found.jobs
    assert found.etag == 'W/"1"'
    assert job.key == "greenhouse:figma:6138981004"
    assert job.company == "Figma"
    assert job.locations == ["San Francisco, CA", "New York, NY", "United States"]
    assert job.posted_at == datetime.fromisoformat("2026-10-19T19:44:50-04:00")
    assert job.text is not None
    assert job.text.splitlines()[1:] == [
        "What you'll do:",
        "- Lead a team.",
        "- Ship & support services.",
    ]


def test_lever(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(200, json=recorded("lever.json")))
    [job] = listing(BoardRef("lever", "palantir", "Palantir"), Ask(http)).jobs
    assert (job.company, job.kind_hint) == ("Palantir", "Internship")
    assert job.locations == ["Honolulu, HI"]
    assert job.posted_at == datetime(2025, 12, 11, 22, 31, 15, 446000, tzinfo=UTC)
    assert job.text is not None
    assert "Requirements\n- Active US Security clearance or eligibility" in job.text
    assert "$6,700/month" in job.text


def test_lever_looks_on_its_european_host_too(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.lever.co":
            return httpx.Response(404, json={"ok": False, "error": "Document not found"})
        return httpx.Response(200, json=recorded("lever.json"))

    assert len(listing(BoardRef("lever", "acme"), Ask(fetcher(handler))).jobs) == 1


def test_ashby(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.startswith(b"/posting-api/job-board/Acme%20Inc?")
        return httpx.Response(200, json=recorded("ashby.json"))

    [job] = listing(BoardRef("ashby", "Acme Inc", "Acme"), Ask(fetcher(handler))).jobs
    assert job.locations == ["London"]
    assert job.pay == Pay("£150K – £315K • Offers Equity", 150000, 315000, "year")
    assert job.text == "ABOUT US\nSierra is the leading platform for customer-facing AI agents."


def test_smartrecruiters_reads_all_pages_and_then_single_jobs(fetcher: Build) -> None:
    offsets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/744000168692684"):
            return httpx.Response(200, json=recorded("smartrecruiters_job.json"))
        offsets.append(request.url.params["offset"])
        return httpx.Response(200, json=recorded("smartrecruiters_page.json"))

    http = fetcher(handler)
    [job] = listing(BoardRef("smartrecruiters", "BoschGroup"), Ask(http)).jobs
    assert offsets == ["0", "100"]
    assert job.text is None
    assert job.locations == ["Barcelona, CT, Spain"]
    read(job, http)
    assert job.text is not None
    assert job.text.splitlines()[-2:] == [
        "Qualifications",
        "- Language Master: Full fluency in Polish is mandatory.",
    ]
    assert job.apply_url.endswith("-polish-customer-service-agent")


def test_workable(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(200, json=recorded("workable.json")))
    [job] = listing(BoardRef("workable", "alloy-partners"), Ask(http)).jobs
    assert job.company == "Alloy Partners"
    assert job.locations == ["Atlanta, Georgia, United States"]
    assert job.posted_at == datetime(2026, 12, 21, 12, tzinfo=UTC)
    assert job.apply_url == "https://apply.workable.com/alloy-partners/j/427D8B6A74/"


WORKDAY = BoardRef("workday", "nvidia.wd5/NVIDIAExternalCareerSite", "NVIDIA")


def test_workday_searches_a_big_company_until_results_stop_being_relevant(fetcher: Build) -> None:
    asked: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"
        )
        body = json.loads(request.content)
        assert body["limit"] == 20
        asked.append((body["searchText"], body["offset"]))
        page = recorded("workday_page.json")
        if body["offset"] > 0:  # Live behaviour: later pages forget the total.
            page["total"] = 0
            page["jobPostings"] = [
                {"title": "Tax Analyst", "externalPath": f"/job/X/Tax_R{body['offset']}"}
            ]
        return httpx.Response(200, json=page)

    ask = Ask(fetcher(handler), None, lambda title: "Software" in title, ("software intern",))
    found = listing(WORKDAY, ask)
    assert asked == [
        ("", 0),
        ("software intern", 0),
        ("software intern", 20),
        ("software intern", 40),
    ]
    assert not found.complete
    assert {job.job_id for job in found.jobs} == {"JR2030226", "JR2029184", "R20", "R40"}
    assert found.jobs[0].locations == []  # "2 Locations" says nothing about where.
    assert found.jobs[1].locations == ["Germany, Munich"]


def test_workday_reads_a_job(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == (
            "/wday/cxs/nvidia/NVIDIAExternalCareerSite"
            "/job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226"
        )
        return httpx.Response(200, json=recorded("workday_job.json"))

    url = (
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
        "/job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226"
    )
    job = Job("workday", WORKDAY.board, "JR2030226", "NVIDIA", "Software Engineering Intern", url)
    read(job, fetcher(handler))
    assert job.locations == ["Armenia, Yerevan", "Armenia, Remote"]
    assert job.posted_at == datetime(2026, 11, 23, 12, tzinfo=UTC)
    assert job.deadline == datetime(2026, 12, 31, 12, tzinfo=UTC)
    assert job.text == "NVIDIA's technology is at the heart of AI revolution."


def test_a_board_that_fails_half_way_gives_no_half_answer(fetcher: Build) -> None:
    """Page one worked and page two did not. Acting on page one alone would close page two."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["offset"] == "0":
            return httpx.Response(200, json=recorded("smartrecruiters_page.json"))
        return httpx.Response(500)

    ref = BoardRef("smartrecruiters", "BoschGroup")
    result = asyncio.run(read_board(ref, Ask(fetcher(handler))))
    assert (result.status, result.listing.jobs, result.spoke) == ("failed", [], False)


@pytest.mark.parametrize("system", sorted(ADAPTERS))
def test_an_answer_of_an_unknown_shape_is_a_failure_and_not_an_empty_board(
    fetcher: Build, system: str
) -> None:
    http = fetcher(lambda request: httpx.Response(200, json={"message": "moved"}))
    board = "acme.wd1/Careers" if system == "workday" else "acme"
    result = asyncio.run(read_board(BoardRef(system, board), Ask(http)))
    assert result.status == "failed"


def test_places_in_one_free_text_field() -> None:
    assert split_places("New York, NY; Austin, TX or Remote (US)") == [
        "New York, NY",
        "Austin, TX",
        "Remote (US)",
    ]
