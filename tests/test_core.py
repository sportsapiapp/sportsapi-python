from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

import sportsapi
from sportsapi import (
    APIConnectionError,
    AsyncSportsAPI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    SportsAPI,
    SportsAPIError,
    UnavailableError,
)

from .conftest import BASE

OK: dict[str, Any] = {"data": {"id": 1}, "meta": {}}


def err(status: int, code: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status, json={"error": {"code": code, "message": f"{code} message"}}, headers=headers
    )


@respx.mock
def test_sends_bearer_key_user_agent_and_encoded_query(client: SportsAPI) -> None:
    route = respx.get(f"{BASE}/v2/fixtures").mock(return_value=httpx.Response(200, json=OK))
    client.fixtures.list(date="2026-11-02", sport="football")
    req = route.calls.last.request
    assert req.headers["authorization"] == "Bearer sk_test_key"
    assert req.headers["user-agent"] == f"sportsapi-python/{sportsapi.__version__}"
    assert dict(req.url.params) == {"date": "2026-11-02", "sport": "football"}  # None left out


@respx.mock
def test_path_parameters_are_positional_and_encoded(client: SportsAPI) -> None:
    route = respx.get(f"{BASE}/v2/fixtures/7/heatmap/42").mock(return_value=httpx.Response(200, json=OK))
    assert client.fixtures.heatmap(7, 42) == OK
    assert route.called
    r2 = respx.get(f"{BASE}/v2/rankings/atp").mock(return_value=httpx.Response(200, json=OK))
    client.rankings.get("atp")
    assert r2.called


@respx.mock
def test_post_body_drops_unset_keys(client: SportsAPI) -> None:
    route = respx.post(f"{BASE}/v2/exports").mock(return_value=httpx.Response(202, json=OK))
    client.exports.create(league=17, season=61627)
    assert json.loads(route.calls.last.request.content) == {"league": 17, "season": 61627}


@pytest.mark.parametrize(
    ("status", "code", "cls"),
    [
        (400, "bad_request", BadRequestError),
        (401, "unauthorized", AuthenticationError),
        (402, "free_trial_ended", PaymentRequiredError),
        (403, "endpoint_not_in_plan", PermissionDeniedError),
        (404, "not_found", NotFoundError),
        (410, "premium_odds_ended", SportsAPIError),
        (429, "quota_exceeded", RateLimitError),
        (500, "internal", ServerError),
        (502, "bad_gateway", ServerError),
    ],
)
@respx.mock
def test_error_per_status(client: SportsAPI, status: int, code: str, cls: type[SportsAPIError]) -> None:
    respx.get(f"{BASE}/v2/sports").mock(return_value=err(status, code))
    with pytest.raises(cls) as info:
        client.sports.list()
    assert info.value.status == status
    assert info.value.code == code
    assert info.value.message == f"{code} message"


@respx.mock
def test_non_json_error_body(client: SportsAPI) -> None:
    respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(404, text="nope"))
    with pytest.raises(NotFoundError) as info:
        client.sports.list()
    assert info.value.code is None
    assert info.value.message == "nope"


@respx.mock
def test_retries_rate_limited_after_retry_after(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(
        side_effect=[err(429, "rate_limited", {"Retry-After": "2"}), httpx.Response(200, json=OK)]
    )
    assert client.sports.list() == OK
    assert route.call_count == 2
    assert sleeps == [2.0]


@respx.mock
def test_retries_503_with_backoff_then_gives_up(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(503, "upstream_unavailable"))
    with pytest.raises(UnavailableError):
        client.sports.list()
    assert route.call_count == 3  # 1 + max_retries (2)
    assert sleeps == [0.5, 1.0]


@respx.mock
def test_retry_after_over_60s_fails_at_once(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(429, "rate_limited", {"Retry-After": "120"}))
    with pytest.raises(RateLimitError) as info:
        client.sports.list()
    assert info.value.retry_after == 120.0
    assert route.call_count == 1
    assert sleeps == []


@pytest.mark.parametrize("code", ["quota_exceeded", "export_limit"])
@respx.mock
def test_quota_and_export_limit_are_not_retried(client: SportsAPI, sleeps: list[float], code: str) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(429, code, {"Retry-After": "1"}))
    with pytest.raises(RateLimitError):
        client.sports.list()
    assert route.call_count == 1


@respx.mock
def test_get_connection_error_is_retried(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(
        side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json=OK)]
    )
    assert client.sports.list() == OK
    assert route.call_count == 2


@respx.mock
def test_post_connection_error_is_not_retried(client: SportsAPI) -> None:
    route = respx.post(f"{BASE}/v2/exports").mock(side_effect=httpx.ConnectError("reset"))
    with pytest.raises(APIConnectionError):
        client.exports.create(league=1, season=2)
    assert route.call_count == 1


@respx.mock
def test_timeout_is_a_connection_error(client: SportsAPI) -> None:
    client.max_retries = 0
    respx.get(f"{BASE}/v2/sports").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(sportsapi.APITimeoutError):
        client.sports.list()


def test_key_and_base_url_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPORTSAPI_API_KEY", "sk_env")
    monkeypatch.setenv("SPORTSAPI_BASE_URL", "http://127.0.0.1:8080/")
    c = SportsAPI()
    assert c.api_key == "sk_env"
    assert c.base_url == "http://127.0.0.1:8080"
    monkeypatch.delenv("SPORTSAPI_BASE_URL")
    assert SportsAPI().base_url == "https://api.sportsapi.app"


def test_no_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPORTSAPI_API_KEY", raising=False)
    with pytest.raises(SportsAPIError, match="no API key"):
        SportsAPI()


@respx.mock
async def test_async_request_and_retry(aclient: AsyncSportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/fixtures/5/lineups").mock(
        side_effect=[err(503, "upstream_unavailable", {"Retry-After": "3"}), httpx.Response(200, json=OK)]
    )
    assert await aclient.fixtures.lineups(5) == OK
    assert route.call_count == 2
    assert sleeps == [3.0]
    await aclient.aclose()


ERRORS = [
    (400, "bad_request", BadRequestError),
    (401, "unauthorized", AuthenticationError),
    (402, "free_trial_ended", PaymentRequiredError),
    (403, "endpoint_not_in_plan", PermissionDeniedError),
    (404, "not_found", NotFoundError),
    (429, "quota_exceeded", RateLimitError),
    (500, "internal_error", ServerError),
]


@pytest.mark.parametrize(("status", "code", "cls"), ERRORS)
@respx.mock
async def test_async_error_per_status_is_not_retried(
    aclient: AsyncSportsAPI, sleeps: list[float], status: int, code: str, cls: type[SportsAPIError]
) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(status, code))
    with pytest.raises(cls) as info:
        await aclient.sports.list()
    assert (info.value.status, info.value.code) == (status, code)
    assert route.call_count == 1
    assert sleeps == []
    await aclient.aclose()


@respx.mock
def test_free_trial_ended_carries_upgrade_url(client: SportsAPI, sleeps: list[float]) -> None:
    body = {
        "error": {"code": "free_trial_ended", "message": "trial ended", "upgradeUrl": "https://x/pricing"}
    }
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(402, json=body))
    with pytest.raises(PaymentRequiredError) as info:
        client.sports.list()
    assert info.value.upgrade_url == "https://x/pricing"
    assert route.call_count == 1
    assert sleeps == []


@respx.mock
def test_rate_limit_headers_are_on_the_error(client: SportsAPI) -> None:
    headers = {
        "Retry-After": "86400",
        "RateLimit-Limit": "500",
        "RateLimit-Remaining": "0",
        "RateLimit-Reset": "86400",
    }
    respx.get(f"{BASE}/v2/sports").mock(return_value=err(429, "quota_exceeded", headers))
    with pytest.raises(RateLimitError) as info:
        client.sports.list()
    assert info.value.retry_after == 86400.0
    assert info.value.headers["ratelimit-remaining"] == "0"  # case-insensitive
    assert info.value.headers["RateLimit-Limit"] == "500"


@respx.mock
def test_500_is_not_retried(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(500, "internal_error"))
    with pytest.raises(ServerError):
        client.sports.list()
    assert route.call_count == 1


@respx.mock
def test_get_timeout_is_retried_with_backoff_then_raised(client: SportsAPI, sleeps: list[float]) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(sportsapi.APITimeoutError):
        client.sports.list()
    assert route.call_count == 3
    assert sleeps == [0.5, 1.0]


@respx.mock
async def test_async_get_timeout_is_retried_post_is_not(aclient: AsyncSportsAPI, sleeps: list[float]) -> None:
    get = respx.get(f"{BASE}/v2/sports").mock(
        side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=OK)]
    )
    assert await aclient.sports.list() == OK
    assert get.call_count == 2
    post = respx.post(f"{BASE}/v2/exports").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(sportsapi.APITimeoutError):
        await aclient.exports.create(league=1, season=2)
    assert post.call_count == 1
    await aclient.aclose()


@respx.mock
async def test_async_rate_limited_over_60s_fails_at_once(
    aclient: AsyncSportsAPI, sleeps: list[float]
) -> None:
    route = respx.get(f"{BASE}/v2/sports").mock(return_value=err(429, "rate_limited", {"Retry-After": "61"}))
    with pytest.raises(RateLimitError):
        await aclient.sports.list()
    assert route.call_count == 1
    assert sleeps == []
    await aclient.aclose()


def test_timeout_is_passed_per_attempt() -> None:
    c = SportsAPI(api_key="k", base_url=BASE, timeout=3.5)
    with respx.mock:
        route = respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(200, json=OK))
        c.sports.list()
        assert route.calls.last.request.extensions["timeout"]["read"] == 3.5
    c.close()


@respx.mock
def test_custom_http_client_is_used_and_not_closed() -> None:
    http = httpx.Client()
    c = SportsAPI(api_key="k", base_url=BASE, http_client=http)
    respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(200, json=OK))
    assert c.sports.list() == OK
    c.close()
    assert not http.is_closed
    http.close()


@respx.mock
def test_last_rate_limit_follows_every_answer(client: SportsAPI) -> None:
    assert client.last_rate_limit is None
    quota = {"RateLimit-Limit": "10000", "RateLimit-Remaining": "9876", "RateLimit-Reset": "3600"}
    respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(200, json=OK, headers=quota))
    client.sports.list()
    assert client.last_rate_limit == {"limit": 10000, "remaining": 9876, "reset": 3600}
    respx.get(f"{BASE}/v2/fixtures/1").mock(
        return_value=err(429, "quota_exceeded", {**quota, "RateLimit-Remaining": "0"})
    )
    with pytest.raises(RateLimitError) as info:
        client.fixtures.get(1)
    assert info.value.rate_limit == {"limit": 10000, "remaining": 0, "reset": 3600}
    assert client.last_rate_limit == info.value.rate_limit


@respx.mock
async def test_async_last_rate_limit(aclient: AsyncSportsAPI) -> None:
    quota = {"RateLimit-Limit": "500", "RateLimit-Remaining": "499", "RateLimit-Reset": "60"}
    respx.get(f"{BASE}/v2/sports").mock(return_value=httpx.Response(200, json=OK, headers=quota))
    await aclient.sports.list()
    assert aclient.last_rate_limit == {"limit": 500, "remaining": 499, "reset": 60}
    await aclient.aclose()


@respx.mock
def test_retry_after_as_an_http_date(client: SportsAPI, sleeps: list[float]) -> None:
    from email.utils import formatdate
    from time import time

    when = formatdate(time() + 30, usegmt=True)
    route = respx.get(f"{BASE}/v2/sports").mock(
        side_effect=[err(503, "upstream_unavailable", {"Retry-After": when}), httpx.Response(200, json=OK)]
    )
    assert client.sports.list() == OK
    assert route.call_count == 2
    assert 25.0 <= sleeps[0] <= 30.0
