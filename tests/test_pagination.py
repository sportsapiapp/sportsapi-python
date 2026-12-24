from __future__ import annotations

from collections.abc import Callable

import httpx
import respx

from sportsapi import AsyncSportsAPI, SportsAPI

from .conftest import BASE


def page(n: int, more: bool) -> httpx.Response:
    return httpx.Response(200, json={"data": [{"id": n}], "meta": {"page": n, "hasNextPage": more}})


def responder(last: int) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["page"])
        return page(n, n < last)

    return answer


@respx.mock
def test_pages_until_has_next_page_is_false(client: SportsAPI) -> None:
    route = respx.get(f"{BASE}/v2/teams/3/fixtures").mock(side_effect=responder(2))
    pages = list(client.teams.fixtures_pages(3, type="recent"))
    assert [p["meta"]["page"] for p in pages] == [0, 1, 2]
    assert all(c.request.url.params["type"] == "recent" for c in route.calls)


@respx.mock
def test_pages_start_at_page_and_stop_at_max_pages(client: SportsAPI) -> None:
    respx.get(f"{BASE}/v2/teams/3/fixtures").mock(side_effect=responder(40))
    pages = list(client.teams.fixtures_pages(3, page=5, max_pages=2))
    assert [p["meta"]["page"] for p in pages] == [5, 6]


@respx.mock
async def test_async_pages(aclient: AsyncSportsAPI) -> None:
    respx.get(f"{BASE}/v2/players/9/fixtures").mock(side_effect=responder(1))
    pages = [p async for p in aclient.players.fixtures_pages(9)]
    assert [p["meta"]["page"] for p in pages] == [0, 1]
    await aclient.aclose()


@respx.mock
def test_pages_follow_next_cursor(client: SportsAPI) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") == "c1":
            assert "page" not in request.url.params
            last = {"page": 1, "hasNextPage": False, "nextCursor": None}
            return httpx.Response(200, json={"data": [], "meta": last})
        first = {"page": 0, "hasNextPage": True, "nextCursor": "c1"}
        return httpx.Response(200, json={"data": [], "meta": first})

    respx.get(f"{BASE}/v2/fixtures").mock(side_effect=answer)
    pages = list(client.fixtures.list_pages(date="2026-11-22", sport="football"))
    assert [p["meta"]["page"] for p in pages] == [0, 1]


@respx.mock
def test_max_pages_zero_reads_nothing(client: SportsAPI) -> None:
    route = respx.get(f"{BASE}/v2/teams/3/fixtures").mock(side_effect=responder(5))
    assert list(client.teams.fixtures_pages(3, max_pages=0)) == []
    assert route.call_count == 0


@respx.mock
async def test_async_pages_follow_next_cursor_and_max_pages(aclient: AsyncSportsAPI) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params.get("cursor", "c0")[1:])
        meta = {"page": n, "hasNextPage": True, "nextCursor": f"c{n + 1}"}
        return httpx.Response(200, json={"data": [], "meta": meta})

    route = respx.get(f"{BASE}/v2/fixtures").mock(side_effect=answer)
    pages = [p async for p in aclient.fixtures.list_pages(date="2026-11-22", max_pages=3)]
    assert [p["meta"]["page"] for p in pages] == [0, 1, 2]
    assert [c.request.url.params.get("cursor") for c in route.calls] == [None, "c1", "c2"]
    await aclient.aclose()


@respx.mock
async def test_pages_from_a_given_cursor_send_no_page(client: SportsAPI, aclient: AsyncSportsAPI) -> None:
    # A walk resumed from a cursor the caller holds: the cursor replaces the page (2026-12-24).
    def answer(request: httpx.Request) -> httpx.Response:
        assert "page" not in request.url.params
        more = request.url.params["cursor"] == "c1"
        meta = {"hasNextPage": more, "nextCursor": "c2" if more else None}
        return httpx.Response(200, json={"data": [], "meta": meta})

    route = respx.get(f"{BASE}/v2/fixtures").mock(side_effect=answer)
    assert len(list(client.fixtures.list_pages(date="2026-11-22", cursor="c1"))) == 2
    assert len([p async for p in aclient.fixtures.list_pages(date="2026-11-22", cursor="c1")]) == 2
    assert [c.request.url.params.get("cursor") for c in route.calls] == ["c1", "c2", "c1", "c2"]
    await aclient.aclose()
