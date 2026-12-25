# SportsAPI for Python

The Python SDK for [SportsAPI](https://sportsapi.app): live scores, fixtures, lineups,
statistics, standings, teams, players and a real-time WebSocket stream for 20+ sports — typed
end to end (every object of the API is a `TypedDict`), sync and `asyncio`.

```bash
pip install sportsapi
# or
uv add sportsapi
```

From source: `pip install "git+https://github.com/sportsapiapp/sportsapi-python@v2.13.0"` (drop the
tag for the latest `main`).

Python ≥ 3.10. Dependencies: `httpx`, `websockets`, `typing-extensions`. Get an API key at
<https://sportsapi.app> (the dashboard lists your keys).

## Quick start

```python
from sportsapi import SportsAPI

client = SportsAPI()  # reads SPORTSAPI_API_KEY, or SportsAPI(api_key=…)

live = client.livescores.list(sport="football")
for fixture in live["data"]:
    print(
        fixture["home"]["name"],
        fixture["homeScore"]["current"],
        "–",
        fixture["awayScore"]["current"],
        fixture["away"]["name"],
    )

# the Premier League (find ids with client.search.query(q="premier league")):
# its newest season, the table and the latest match
season = client.leagues.seasons(195828)["data"][0]["id"]
table = client.leagues.standings(195828, season=season)["data"]
recent = client.leagues.fixtures(195828, season=season, type="recent")["data"]
lineups = client.fixtures.lineups(recent[0]["id"])["data"]
print(table[0]["team"]["name"], lineups["confirmed"])
```

Every method returns the API's envelope — `{"data": …, "meta": {…}}` — typed per operation.
Method names come from the API's operation ids: `fixtures.lineups` → `client.fixtures.lineups`,
`leagues.topPlayers` → `client.leagues.top_players`. Path parameters are positional; query
parameters keyword-only, with the API's own names (`season`, `type`, `page`, `q`); an optional
one left out is not sent and the API's default applies (named in each docstring).

### Async

```python
import asyncio
from sportsapi import AsyncSportsAPI


async def main() -> None:
    async with AsyncSportsAPI() as client:
        fixture = await client.fixtures.get(211521)
        print(fixture["data"]["status"]["description"])


asyncio.run(main())
```

### Paging

Operations with a `page` parameter and `meta.hasNextPage` also have a `…_pages` iterator. It
starts at `page` (default 0) and stops when `hasNextPage` is false or after `max_pages` pages
(`max_pages=0` reads none); where a
page carries `meta.nextCursor` (`fixtures.list_pages`) it follows the cursor, so a list that
changes while you read repeats or skips nothing:

```python
for page in client.teams.fixtures_pages(3758, type="recent", max_pages=3):  # Arsenal
    for fixture in page["data"]:
        ...

async for page in aclient.leagues.player_statistics_pages(195828, season=200386):
    ...
```

If the last page has `meta["truncated"]`, the list may go on past the last page the API serves, and
`meta["hint"]` says how to reach the rest.

### Errors and retries

```python
from sportsapi import (
    APIConnectionError,
    AuthenticationError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    SportsAPIError,
)

try:
    client.fixtures.win_probability(211521)
except AuthenticationError:  # 401: missing, invalid or revoked key
    ...
except PaymentRequiredError as e:  # 402 free_trial_ended: e.upgrade_url links the plans
    ...
except PermissionDeniedError as e:  # 403: e.code == "endpoint_not_in_plan", "history_not_in_plan", …
    ...
except NotFoundError as e:  # 404: not_found, no_data, not_supported
    ...
except RateLimitError as e:  # 429: rate_limited (after the retries), quota_exceeded, export_limit
    print(e.retry_after, e.headers.get("RateLimit-Remaining"), e.headers.get("RateLimit-Reset"))
except APIConnectionError:  # no answer: DNS, refused, reset; APITimeoutError is one of these
    ...
except SportsAPIError as e:  # every error: e.status, e.code, e.message, e.retry_after, e.body
    ...
```

| Status | Class | Retried |
|---|---|---|
| 400 | `BadRequestError` | no |
| 401 | `AuthenticationError` | no |
| 402 | `PaymentRequiredError` | no |
| 403 | `PermissionDeniedError` | no |
| 404 | `NotFoundError` | no |
| 429 `rate_limited` | `RateLimitError` | yes, after `Retry-After` (at most 60 s; a longer one fails at once) |
| 429 `quota_exceeded`, `export_limit` | `RateLimitError` | no |
| 503 | `UnavailableError` | yes, after `Retry-After`, else 0.5 s doubling with ±25 % jitter |
| other 5xx | `ServerError` | no |
| no answer | `APIConnectionError` | GET only (a POST may have been processed) |
| timeout | `APITimeoutError` | GET only |

The table is per request; `max_retries` (default 2) caps the retries. `client.last_rate_limit`
holds the quota the last answer reported — `{"limit", "remaining", "reset"}` from the
`RateLimit-*` headers, `reset` in seconds — and every error carries its answer's as
`e.rate_limit`. Options:
`SportsAPI(api_key=…, base_url=…, timeout=30.0, max_retries=2, http_client=…)` — `timeout` is
seconds per attempt (`None`: no limit); `SPORTSAPI_BASE_URL` overrides the base URL. Pass your
own `httpx.Client` (`httpx.AsyncClient` for `AsyncSportsAPI`) for a proxy, a custom transport
or connection limits; the SDK does not close a client it did not create:

```python
import httpx

client = SportsAPI(http_client=httpx.Client(proxy="http://proxy.example.com:8080"))
```

## WebSocket stream (Business and Enterprise plans)

```python
with client.stream(["livescores", "league:195828", "fixture:211521"]) as stream:
    for frame in stream:
        if frame["type"] == "delta":
            print(frame["id"], frame["changes"])
        # the merged state, at any time:
        in_play = stream.fixtures("livescores")  # {id: Fixture}
        match = stream.fixture(211521)  # Fixture | None
```

`race(id)` holds a `race:{id}` channel, `odds(id)` an `odds:{id}` channel (markets merged by
`key`, `merge_odds`) and `tracking(id)` a `tracking:{id}` channel: the snapshot with every
`ball` frame appended, `trackedEvent` added by key, `timelineEvent` upserted or removed by
key in `timeline` and `trackingStatus` applied (`merge_tracking`).

The stream mints a single-use ticket (`POST /v2/stream/ticket` — your key never goes into a
WebSocket URL), subscribes, and keeps every channel's state current: snapshots, `fixture`
frames and deltas merged (`merge_patch`), fixtures leaving list channels when they finish. It
tracks each channel's `seq`, asks for a `resync` on a gap (the state is right again; the lost
frames themselves do not come), and reconnects by itself with a fresh ticket and `lastSeq` (the server replays what was missed). It ends with `StreamError`
only when the server closed it for a policy reason (key revoked, plan changed). `subscribe()`,
`unsubscribe()` and `close()` work while it runs; `async for frame in aclient.stream([...])`
is the asyncio form. Every frame is a typed `WsFrame` — narrow it on `frame["type"]`.

A resync brings the channel's state up to date, not the skipped frames themselves. When a `snapshot`
comes that no subscribe asked for, read the match's events and statistics over REST again.

A connection can die without a close (a sleep, a switch to another network): the stream drops
one that brought nothing — not even the server's `ping` — for 2.5 heartbeats and connects again
at once. After any reconnect it calls `on_reconnected(seconds_down)`; read REST again there for
what you show, since frames sent while it was down are replayed only on plans with replay:
`client.stream([...], on_reconnected=lambda down: refresh())`.

A stream ends with an error only when no reconnect could help: the ticket refused with 401
(`AuthenticationError`), 402 (`PaymentRequiredError`), 403 (`PermissionDeniedError` — a plan
without WebSocket access gets `ws_not_available`) or 429 `quota_exceeded` (`RateLimitError`), or
the server closing it for a policy reason (`StreamError`). Failures it recovers from by
reconnecting (a ticket mint answering 5xx, a refused connection) go to `on_error`, else to the
`sportsapi` logger: `client.stream([...], on_error=lambda e: log.warning("stream: %s", e))`. A
frame that is not JSON is skipped and logged. A WebSocket protocol other than the one this SDK speaks
(`sportsapi.PROTOCOL_VERSION`) is a `StreamError` — update the SDK. `connect_options` are passed
to the `websockets` connect call (for example a `proxy`, or `source_address` / `local_addr` to bind
a local address); the ticket goes through the client's `http_client`.

After a skipped frame and a lost connection, frames you already received can arrive again, in order. If you count or sum frames, remember the `channel` + `seq` pairs you handled. Do not drop every frame with a `seq` below your highest: the missed frame is one of them.

Docs: <https://sportsapi.app/docs> · OpenAPI: <https://api.sportsapi.app/v2/openapi.json>
