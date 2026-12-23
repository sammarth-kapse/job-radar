from __future__ import annotations

import asyncio
from collections.abc import Callable
from itertools import pairwise

import httpx
import pytest

from job_radar.http import Fetcher, FetchError, HostPacer, NotFound, Refused, SharedPace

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
        for _ in range(5):
            with pytest.raises(Refused):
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


def test_one_refusal_slows_every_host_of_a_service_and_good_answers_speed_it_up(
    fetcher: Build,
) -> None:
    """One company's 429 is a message for all of them, and a burst of them is one message."""
    answers = iter([429, 429, 429])

    async def slow_service(request: httpx.Request) -> httpx.Response:
        status = next(answers, 200)
        await asyncio.sleep(0.02)
        return httpx.Response(status, json={})

    pace = SharedPace(rate=2_000, slowest=10, fastest=4_000)
    http = fetcher(slow_service, shared={"boards.example": pace}, first_pause=0.05)

    async def scenario() -> None:
        await asyncio.gather(*(http.get(f"https://c{n}.boards.example/") for n in range(40)))

    asyncio.run(scenario())
    assert (pace.slowdowns, pace.rate) == (1, 1_000)

    async def quiet_stretch() -> None:
        for _ in range(60):
            await http.get(URL)

    asyncio.run(quiet_stretch())
    assert pace.rate > 1_000
