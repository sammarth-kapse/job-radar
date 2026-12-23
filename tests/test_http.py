from __future__ import annotations

import asyncio
from collections.abc import Callable
from itertools import pairwise

import httpx
import pytest

from job_radar.http import Fetcher, FetchError, HostPacer, NotFound, Refused, Stopped, service_of

Build = Callable[..., Fetcher]
URL = "https://boards.example/jobs"


def test_requests_to_one_host_are_spaced_and_hosts_do_not_wait_for_each_other() -> None:
    async def scenario() -> dict[str, list[float]]:
        pacer = HostPacer(rate=50)
        starts: dict[str, list[float]] = {"a": [], "b": []}

        async def one(host: str) -> None:
            await pacer.turn(host)
            starts[host].append(asyncio.get_running_loop().time())

        await asyncio.gather(*(one(host) for host in "aaabbb"))
        return starts

    starts = asyncio.run(scenario())
    for times in starts.values():
        assert all(later - earlier >= 0.019 for earlier, later in pairwise(times))
    assert abs(starts["a"][0] - starts["b"][0]) < 0.01


def test_a_busy_host_is_asked_again_and_then_answers(fetcher: Build) -> None:
    answers = iter([httpx.Response(503), httpx.Response(429), httpx.Response(200, json=[1])])
    http = fetcher(lambda request: next(answers))
    assert asyncio.run(http.get(URL)).json() == [1]
    assert http.requests == {"boards.example": 3}


def test_a_known_etag_is_sent_and_304_means_unchanged(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["if-none-match"] == 'W/"abc"'
        return httpx.Response(304)

    assert asyncio.run(fetcher(handler).get(URL, etag='W/"abc"')).unchanged


def test_404_is_an_answer_and_is_not_retried(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(404))
    with pytest.raises(NotFound):
        asyncio.run(http.get(URL))
    assert http.requests == {"boards.example": 1}


def test_a_host_that_keeps_refusing_is_left_alone(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(403), refusals_before_stop=2)

    async def scenario() -> None:
        for number in range(5):
            with pytest.raises(Refused if number < 2 else Stopped):
                await http.get(URL)

    asyncio.run(scenario())
    assert http.requests == {"boards.example": 2}
    assert http.stopped_hosts == ["boards.example"]


def test_a_broken_connection_is_a_failure_and_never_a_missing_page(fetcher: Build) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(FetchError) as caught:
        asyncio.run(fetcher(handler).get(URL))
    assert not isinstance(caught.value, NotFound)


def test_a_human_check_is_a_refusal_and_is_never_tried_again(fetcher: Build) -> None:
    http = fetcher(lambda request: httpx.Response(429, headers={"cf-mitigated": "challenge"}))
    with pytest.raises(Refused, match="human check"):
        asyncio.run(http.get(URL))
    assert http.requests == {"boards.example": 1}


def test_companies_on_workday_share_one_pace() -> None:
    assert service_of("https://acme.wd1.myworkdayjobs.com/x") == service_of(
        "https://other.wd5.myworkdayjobs.com/y"
    )
    assert service_of(URL) == "boards.example"
