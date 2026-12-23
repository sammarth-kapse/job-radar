"""Polite HTTP.

Every request goes through one `Fetcher`, so the manners live in one place: a pace per host,
conditional requests, back-off that the whole host shares, and a breaker that stops asking a
host that keeps refusing. Callers get a `Reply` or one of three exceptions, and never have to
look at a status code.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from job_radar import USER_AGENT

RETRYABLE = {408, 425, 429, 500, 502, 503, 504}
REFUSALS = {401, 403, 429}
LONGEST_PAUSE = 60.0


class FetchError(Exception):
    """The request did not produce an answer. This never means that a job is gone."""


class NotFound(FetchError):
    """404 or 410: the host answered, and there is nothing at this address."""


class Refused(FetchError):
    """The host said no, or has said no often enough that we stopped asking."""


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: bytes
    etag: str | None = None

    @property
    def unchanged(self) -> bool:
        return self.status == 304

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as error:
            raise FetchError("answer was not JSON") from error


class HostPacer:
    """Hands out start times, so requests to one host begin at least `1 / rate` apart."""

    def __init__(self, rate: float) -> None:
        self._gap = 1 / rate
        self._next_start: dict[str, float] = {}

    async def turn(self, host: str) -> None:
        clock = asyncio.get_running_loop().time
        while True:
            now = clock()
            start = max(now, self._next_start.get(host, 0.0))
            if start <= now:
                self._next_start[host] = now + self._gap
                return
            await asyncio.sleep(start - now)

    def hold(self, host: str, seconds: float) -> None:
        """Nobody starts a request to this host for a while, not only the task that was told."""
        until = asyncio.get_running_loop().time() + seconds
        self._next_start[host] = max(until, self._next_start.get(host, 0.0))


class SharedPace:
    """One pace for many hosts that are one service behind the scenes.

    Every Workday company has a host name of its own, but the limit is per caller across all of
    them, and it is not published. So the pace is found the way TCP finds one: a little faster
    after a stretch of good answers, half as fast after a "too many requests".
    """

    def __init__(self, rate: float, slowest: float, fastest: float) -> None:
        self.rate = rate
        self.slowdowns = 0
        self._slowest, self._fastest = slowest, fastest
        self._next_start = 0.0
        self._slowed_at = -1.0
        self._good = 0

    async def turn(self) -> float:
        """Wait for a start time and return it."""
        clock = asyncio.get_running_loop().time
        while True:
            now = clock()
            if now >= self._next_start:
                self._next_start = now + 1 / self.rate
                return now
            await asyncio.sleep(self._next_start - now)

    def went_well(self) -> None:
        self._good += 1
        if self._good >= 60:
            self._good = 0
            self.rate = min(self._fastest, self.rate * 1.15)

    def too_fast(self, started: float, pause: float) -> None:
        """Slow down, once per burst: requests already under way will be refused as well."""
        now = asyncio.get_running_loop().time()
        self._next_start = max(self._next_start, now + pause)
        if started > self._slowed_at:
            self._slowed_at = now + pause
            self.slowdowns += 1
            self._good = 0
            self.rate = max(self._slowest, self.rate / 2)


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        rate: float = 2.0,
        attempts: int = 4,
        first_pause: float = 2.0,
        refusals_before_stop: int = 5,
        shared: Mapping[str, SharedPace] | None = None,
    ) -> None:
        self._client = client
        self._pacer = HostPacer(rate)
        self._attempts = attempts
        self._first_pause = first_pause
        self._limit = refusals_before_stop
        self._refusals: dict[str, int] = {}
        self.shared = dict(shared or {})
        """Pace by the ending of a host name."""
        self.requests: dict[str, int] = {}

    @property
    def stopped_hosts(self) -> list[str]:
        return sorted(host for host, count in self._refusals.items() if count >= self._limit)

    async def get(
        self, url: str, *, params: Mapping[str, str] | None = None, etag: str | None = None
    ) -> Reply:
        headers = {"If-None-Match": etag} if etag else {}
        return await self._send("GET", url, params=params, headers=headers)

    async def post(self, url: str, body: Mapping[str, Any]) -> Reply:
        return await self._send("POST", url, json=body)

    async def _send(self, method: str, url: str, **options: Any) -> Reply:
        host = urlsplit(url).netloc
        service = next((name for name in self.shared if host.endswith(name)), host)
        pace = self.shared.get(service)
        problem = "no attempt made"
        refused = False
        for attempt in range(self._attempts):
            if self._refusals.get(service, 0) >= self._limit:
                raise Refused(f"{service} kept refusing, so this run stopped asking")
            await self._pacer.turn(host)
            started = await pace.turn() if pace else 0.0
            self.requests[host] = self.requests.get(host, 0) + 1
            try:
                response = await self._client.request(method, url, **options)
            except httpx.HTTPError as error:
                problem, refused = type(error).__name__, False
                pause = self._backoff(attempt)
            else:
                status = response.status_code
                if status < 400 or status in (404, 410):
                    self._refusals[service] = 0
                    if pace:
                        pace.went_well()
                    if status >= 400:
                        raise NotFound(f"HTTP {status}")
                    return Reply(status, response.content, response.headers.get("etag"))
                problem, refused = f"HTTP {status}", status in REFUSALS
                if status not in RETRYABLE:
                    break
                pause = _retry_after(response) or self._backoff(attempt)
                if pace and status == 429:
                    pace.too_fast(started, min(pause, LONGEST_PAUSE))
                    continue
            if attempt + 1 < self._attempts:
                self._pacer.hold(host, min(pause, LONGEST_PAUSE))
        if refused:
            self._refusals[service] = self._refusals.get(service, 0) + 1
            raise Refused(problem)
        raise FetchError(problem)

    def _backoff(self, attempt: int) -> float:
        return self._first_pause * 2.0**attempt * random.uniform(0.8, 1.2)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "")
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/html;q=0.8, */*;q=0.5",
        },
        timeout=httpx.Timeout(45.0, connect=15.0),
        limits=httpx.Limits(max_connections=120, max_keepalive_connections=60),
        follow_redirects=True,
    )
