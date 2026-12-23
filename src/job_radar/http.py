"""Polite HTTP.

Every request goes through one `Fetcher`, so the manners live in one place: a pace per host,
conditional requests, back-off that the whole host shares, and a breaker that stops asking a
host that keeps refusing. A bot check is a refusal: it is never retried, let alone answered.
Callers get a `Reply` or an exception, and never have to look at a status code.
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
    """The host said no: a 401, 403 or 429, or a page that asks for proof of being human."""


class Stopped(FetchError):
    """Not asked at all, because the host refused several times in a row in this run."""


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


def service_of(url: str) -> str:
    """The host to be polite to. Workday gives every company a host name of its own, but behind
    them is one service, so they count as one."""
    host = urlsplit(url).netloc
    return "myworkdayjobs.com" if host.endswith(".myworkdayjobs.com") else host


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        rate: float = 2.0,
        attempts: int = 4,
        first_pause: float = 2.0,
        refusals_before_stop: int = 5,
    ) -> None:
        self._client = client
        self._pacer = HostPacer(rate)
        self._attempts = attempts
        self._first_pause = first_pause
        self._limit = refusals_before_stop
        self._refusals: dict[str, int] = {}
        self._stopped: set[str] = set()
        self.requests: dict[str, int] = {}

    @property
    def stopped_hosts(self) -> list[str]:
        return sorted(self._stopped)

    async def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        etag: str | None = None,
        gone_when: bytes = b"",
    ) -> Reply:
        """`gone_when`: words in a 403 with which this system says that a page was taken down."""
        headers = {"If-None-Match": etag} if etag else {}
        return await self._send("GET", url, gone_when, params=params, headers=headers)

    async def post(self, url: str, body: Mapping[str, Any]) -> Reply:
        return await self._send("POST", url, json=body)

    async def _send(self, method: str, url: str, gone_when: bytes = b"", **options: Any) -> Reply:
        host = service_of(url)
        problem = "no attempt made"
        refused = False
        for attempt in range(self._attempts):
            if host in self._stopped:
                raise Stopped(f"{host} kept refusing, so this run stopped asking")
            await self._pacer.turn(host)
            self.requests[host] = self.requests.get(host, 0) + 1
            try:
                response = await self._client.request(method, url, **options)
            except httpx.HTTPError as error:
                problem, refused = type(error).__name__, False
                pause = self._backoff(attempt)
            else:
                status = response.status_code
                if status < 400:
                    self._refusals[host] = 0
                    return Reply(status, response.content, response.headers.get("etag"))
                taken_down = status == 403 and gone_when and gone_when in response.content
                if status in (404, 410) or taken_down:
                    self._refusals[host] = 0
                    raise NotFound(f"HTTP {status}")
                problem, refused = f"HTTP {status}", status in REFUSALS
                if "cf-mitigated" in response.headers:
                    # A page that asks for proof of being human. We are not, so that is a no.
                    problem, refused = "asked for a human check", True
                    break
                if status not in RETRYABLE:
                    break
                pause = _retry_after(response) or self._backoff(attempt)
            if attempt + 1 < self._attempts:
                self._pacer.hold(host, min(pause, LONGEST_PAUSE))
        if refused:
            self._refusals[host] = self._refusals.get(host, 0) + 1
            if self._refusals[host] >= self._limit:
                self._stopped.add(host)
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
