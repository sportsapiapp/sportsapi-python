"""Production smoke test, skipped without a key.

``TESTS_MAY_REACH_HOSTS=api.sportsapi.app SPORTSAPI_API_KEY=sk_live_… uv run pytest -m live``
"""

from __future__ import annotations

import os

import pytest

from sportsapi import AsyncSportsAPI, NotFoundError, SportsAPI

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("SPORTSAPI_API_KEY"), reason="needs SPORTSAPI_API_KEY"),
]


def test_live_rest() -> None:
    with SportsAPI() as client:
        sports = client.sports.list()
        assert any(s["slug"] == "football" for s in sports["data"])
        live = client.livescores.list(sport="football")
        assert live["meta"].get("count") == len(live["data"])
        with pytest.raises(NotFoundError):
            client.fixtures.get(999_999_999_999)


async def test_live_async() -> None:
    async with AsyncSportsAPI() as client:
        hits = await client.search.query(q="arsenal")
        assert hits["data"]
