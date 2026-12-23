from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_radar.http import Fetcher

FIXTURES = Path(__file__).parent / "fixtures"
Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]
)


def recorded(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def fetcher() -> Callable[..., Fetcher]:
    """A `Fetcher` that talks to a function in place of the network, without real waiting."""

    def build(handler: Handler, **options: Any) -> Fetcher:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return Fetcher(client, **{"rate": 10_000.0, "first_pause": 0.001, **options})

    return build
