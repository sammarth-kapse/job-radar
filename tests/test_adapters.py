"""Each adapter against a response recorded from the live system, shortened by hand."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from conftest import recorded
from job_radar.adapters import ADAPTERS, Ask, BoardRef, Listing
from job_radar.adapters.greenhouse import kind_in, split_places
from job_radar.crawl import read_board
from job_radar.http import Fetcher, NotFound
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


def test_greenhouse_companies_name_the_kind_of_job_in_a_field_of_their_own() -> None:
    fields: list[dict[str, Any]] = [
        {"name": "Employment Type", "value": "Summer Internship"},
        {"name": "Talent identifier", "value": "Intern Conversion"},
        {"name": "Time Type", "value": None},
        {"name": "Duration", "value": "June-September"},
    ]
    assert kind_in(fields) == "Summer Internship"
    assert kind_in([]) == ""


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


def test_ashby_reads_the_careers_page_of_a_company_without_a_feed(fetcher: Build) -> None:
    posting = {
        "@type": "JobPosting",
        "description": "<p>Build things</p>",
        "datePosted": "2026-12-01",
    }
    brief = {
        "id": "928f",
        "title": "Software Engineer Intern ",
        "locationName": "San Francisco, CA",
        "secondaryLocations": [{"locationName": "Remote (US)"}],
        "workplaceType": "Hybrid",
        "employmentType": "Intern",
    }
    company = {"name": "Acme", "allowJobPostIndexing": True}
    data = {"organization": company, "jobBoard": {"jobPostings": [brief]}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(404)
        if request.url.path == "/acme/928f":
            block = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
            return httpx.Response(200, text=block)
        return httpx.Response(200, text=f"<script>window.__appData = {json.dumps(data)};</script>")

    http, ref = fetcher(handler), BoardRef("ashby", "acme")
    [job] = listing(ref, Ask(http)).jobs
    assert (job.company, job.title, job.text) == ("Acme", "Software Engineer Intern", None)
    assert job.locations == ["San Francisco, CA", "Remote (US)"]
    read(job, http)
    assert (job.text, job.posted_at) == ("Build things", datetime(2026, 12, 1, 12, tzinfo=UTC))

    company["allowJobPostIndexing"] = False  # It asks not to be found that way.
    with pytest.raises(NotFound):
        listing(ref, Ask(http))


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


class WorkdayList:
    """A list of numbered jobs that behaves like the live one."""

    def __init__(self, ages: list[int], title: str = "Software Engineer") -> None:
        self.jobs = [
            {
                "title": title,
                "externalPath": f"/job/Austin/Engineer_R{number}",
                "locationsText": "Austin, TX",
                "postedOn": f"Posted {age} Days Ago" if age else "Posted Today",
            }
            for number, age in enumerate(ages)
        ]
        self.asked: list[tuple[str, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        search, offset = body["searchText"], body["offset"]
        self.asked.append((search, offset))
        page = self.jobs[offset : offset + body["limit"]]
        if search and offset >= 20:
            page = [{**job, "title": "Tax Analyst"} for job in page]
        # Later pages say that there are no jobs at all.
        return httpx.Response(
            200, json={"total": 0 if offset else len(self.jobs), "jobPostings": page}
        )


def test_workday_list_as_recorded(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(200, json=recorded("workday_page.json")))
    ask = Ask(http, known=lambda job_id: False)
    first, second = listing(WORKDAY, ask).jobs
    assert first.key == "workday:nvidia.wd5/NVIDIAExternalCareerSite:JR2030226"
    assert first.locations == []  # "2 Locations" says nothing about where.
    assert second.locations == ["Germany, Munich"]
    assert second.apply_url == (
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
        "/job/Germany-Munich/Software-Engineering-Intern---2027_JR2029184"
    )


def test_workday_reads_every_page_of_a_normal_company(fetcher: Build) -> None:
    live = WorkdayList(ages=[1] * 50)
    found = listing(WORKDAY, Ask(fetcher(live), searches=("software",)))
    assert live.asked == [("", 0), ("", 20), ("", 40)]
    assert (len(found.jobs), found.complete, found.pinned) == (50, True, 0)


def test_workday_searches_a_big_company_until_results_stop_being_relevant(fetcher: Build) -> None:
    live = WorkdayList(ages=[1] * 1000)
    ask = Ask(fetcher(live), None, lambda title: "Software" in title, ("software",))
    found = listing(WORKDAY, ask)
    # Three pages to look for pinned jobs, then the search: nothing new on two pages, so stop.
    assert live.asked == [("", 0), ("", 20), ("", 40), ("software", 0), ("software", 20)]
    assert not found.complete


def test_workday_news_is_looked_for_below_the_pinned_jobs(fetcher: Build) -> None:
    """36 old jobs pinned to the top, all known. The two new ones come after them."""
    live = WorkdayList(ages=[30] * 36 + [0, 0] + [5] * 62)
    assert listing(WORKDAY, Ask(fetcher(live))).pinned == 36

    live.asked.clear()
    new = {"R36", "R37"}
    ask = Ask(fetcher(live), known=lambda job_id: job_id not in new, pinned=36)
    found = listing(WORKDAY, ask)
    assert new <= {job.job_id for job in found.jobs}
    assert live.asked == [("", 0), ("", 20), ("", 40)]
    assert not found.complete


def test_workday_news_is_one_request_when_there_is_none(fetcher: Build) -> None:
    live = WorkdayList(ages=[1] * 100)
    listing(WORKDAY, Ask(fetcher(live), known=lambda job_id: True))
    assert live.asked == [("", 0)]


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


def test_workday_says_permission_denied_when_a_job_was_taken_down(fetcher: Build) -> None:
    answer = {"errorCode": "S22", "httpStatus": 403, "message": "permission denied"}
    http = fetcher(lambda request: httpx.Response(403, json=answer))
    url = "https://acme.wd1.myworkdayjobs.com/Careers/job/X/Engineer_R1"
    with pytest.raises(NotFound):
        read(Job("workday", "acme.wd1/Careers", "R1", "Acme", "Engineer", url), http)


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
