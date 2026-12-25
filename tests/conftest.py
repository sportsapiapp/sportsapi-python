from __future__ import annotations

from collections.abc import Iterator

import pytest

from sportsapi import AsyncSportsAPI, SportsAPI

from . import network

network.install()

BASE = "https://api.test"


def _no_jitter(a: float, b: float) -> float:
    return 1.0


@pytest.fixture(autouse=True)
def _stays_on_this_machine() -> Iterator[None]:
    yield
    tries = list(network.tries)
    network.tries.clear()
    assert tries == [], "refused: tests stay on this machine (tests/network.py)"


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(sleeps: list[float]) -> Iterator[SportsAPI]:
    c = SportsAPI(api_key="sk_test_key", base_url=BASE)
    c._sleep = sleeps.append
    c._random = _no_jitter
    yield c
    c.close()


@pytest.fixture
def aclient(sleeps: list[float]) -> AsyncSportsAPI:
    c = AsyncSportsAPI(api_key="sk_test_key", base_url=BASE)

    async def record(s: float) -> None:
        sleeps.append(s)

    c._sleep = record
    c._random = _no_jitter
    return c
