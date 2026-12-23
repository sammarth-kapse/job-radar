"""Each adapter against a response recorded from the live system, shortened by hand."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

import httpx

from conftest import recorded
from job_radar.adapters import Ask, BoardRef
from job_radar.adapters.greenhouse import Greenhouse, split_places
from job_radar.http import Fetcher

Build = Callable[..., Fetcher]


def test_greenhouse(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == (
            "https://boards-api.greenhouse.io/v1/boards/figma/jobs?content=true"
        )
        return httpx.Response(200, json=recorded("greenhouse.json"), headers={"etag": 'W/"1"'})

    ref = BoardRef("greenhouse", "figma")
    listing = asyncio.run(Greenhouse().list_jobs(ref, Ask(fetcher(handler))))
    [job] = listing.jobs
    assert listing.etag == 'W/"1"'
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


def test_places_in_one_free_text_field() -> None:
    assert split_places("New York, NY; Austin, TX or Remote (US)") == [
        "New York, NY",
        "Austin, TX",
        "Remote (US)",
    ]
