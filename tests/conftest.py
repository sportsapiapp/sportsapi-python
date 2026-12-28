from __future__ import annotations

import os
import sys
from collections.abc import Iterator

import pytest

from sportsapi import AsyncSportsAPI, SportsAPI

from . import network, wall

network.install()

BASE = "https://api.test"


def _no_jitter(a: float, b: float) -> float:
    return 1.0


def pytest_configure(config: pytest.Config) -> None:
    """Before any test is even collected: the same command again, behind the wall."""
    command = wall.command()
    if command is None:
        return
    capture = config.pluginmanager.getplugin("capturemanager")
    if capture is not None:
        # pytest holds stdout and stderr by now; the new run needs the real ones.
        capture.stop_global_capturing()
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(command[0], command, wall.environment())


@pytest.fixture(autouse=True)
def _stays_on_this_machine() -> Iterator[None]:
    yield
    tries = list(network.tries)
    network.tries.clear()
    assert tries == [], "refused: tests stay on this machine (tests/network.py)"


def pytest_sessionfinish(session: pytest.Session) -> None:
    """What a thread tried after the last test: no test is left to fail, so the run does."""
    if network.tries:
        print(f"\nFAILED: tried to leave the machine after the last test: {network.tries}")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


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
