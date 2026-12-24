"""The hand-written transport: auth, request building, retries, errors and paging.

The generated resource classes call `_request` / `_arequest` on the client; everything about HTTP
lives here (the README's rules: retries on 429 ``rate_limited`` and 503 only,
``Retry-After`` honoured up to 60 s, connection errors retried on GET only).
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import quote

import httpx

from ._exceptions import (
    APIConnectionError,
    APITimeoutError,
    RateLimitInfo,
    SportsAPIError,
    rate_limit_of,
    status_error,
)
from ._version import __version__

if TYPE_CHECKING:
    from ._stream import AsyncStream, Stream

__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "DEFAULT_BASE_URL",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT",
    "AsyncAPIClient",
    "AsyncResource",
    "SyncAPIClient",
    "SyncResource",
    "path_segment",
]

DEFAULT_BASE_URL = "https://api.sportsapi.app"
API_KEY_ENV = "SPORTSAPI_API_KEY"
BASE_URL_ENV = "SPORTSAPI_BASE_URL"
DEFAULT_TIMEOUT = 30.0
"""Seconds per attempt."""
DEFAULT_MAX_RETRIES = 2

INITIAL_BACKOFF = 0.5
MAX_WAIT = 60.0
"""No single wait is longer: a longer ``Retry-After`` fails at once."""

QueryValue = str | int | float | bool | None

_T = TypeVar("_T")


def path_segment(value: str | int) -> str:
    """One path parameter, percent-encoded."""
    return quote(str(value), safe="")


def _encode(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _query(query: Mapping[str, QueryValue] | None) -> dict[str, str] | None:
    if not query:
        return None
    out = {k: _encode(v) for k, v in query.items() if v is not None}
    return out or None


def _body(body: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if body is None:
        return None
    return {k: v for k, v in body.items() if v is not None}


class _BaseClient:
    api_key: str
    base_url: str
    timeout: float | None
    max_retries: int
    last_rate_limit: RateLimitInfo | None
    """The quota the last answer reported (``RateLimit-*`` headers; None before the first)."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        key = api_key or os.environ.get(API_KEY_ENV)
        if not key:
            raise SportsAPIError(f"no API key: pass api_key= or set {API_KEY_ENV}")
        self.api_key = key
        self.base_url = (base_url or os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.last_rate_limit = None
        # Replaced by tests (no real sleeping, no jitter).
        self._random: Callable[[float, float], float] = random.uniform

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": f"sportsapi-python/{__version__}",
            "Accept": "application/json",
        }

    def _backoff(self, attempt: int) -> float:
        return min(INITIAL_BACKOFF * 2.0**attempt, MAX_WAIT) * self._random(0.75, 1.25)

    def _retry_wait(self, err: SportsAPIError, attempt: int, method: str) -> float | None:
        """Seconds to wait before attempt ``attempt + 1``, or None to fail now."""
        if attempt >= self.max_retries:
            return None
        if isinstance(err, APIConnectionError):
            # A POST may have been processed; only a GET is safe to send again.
            return self._backoff(attempt) if method == "GET" else None
        if err.status == 503 or (err.status == 429 and err.code in (None, "rate_limited")):
            if err.retry_after is not None:
                return err.retry_after if err.retry_after <= MAX_WAIT else None
            return self._backoff(attempt)
        return None

    @staticmethod
    def _transport_error(exc: Exception) -> SportsAPIError:
        if isinstance(exc, httpx.TimeoutException):
            return APITimeoutError(f"request timed out: {exc}")
        return APIConnectionError(f"connection error: {exc}")

    def _answer(self, resp: httpx.Response) -> SportsAPIError | None:
        """Note the answer's quota; None for a success, else its error."""
        rate_limit = rate_limit_of(resp.headers)
        if rate_limit is not None:
            self.last_rate_limit = rate_limit
        if resp.status_code < 400:
            return None
        return status_error(resp.status_code, resp.text, resp.headers)

    @staticmethod
    def _decode(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise SportsAPIError(
                f"answer is not JSON (HTTP {resp.status_code})", status=resp.status_code, body=resp.text
            ) from exc


class SyncAPIClient(_BaseClient):
    """The synchronous transport. Usable as a context manager (closes its HTTP connections).

    Args:
        api_key: Your API key (``sk_live_…``); default ``SPORTSAPI_API_KEY``.
        base_url: Default ``SPORTSAPI_BASE_URL``, else ``https://api.sportsapi.app``.
        timeout: Seconds per attempt (default 30; None = no limit).
        max_retries: Retries after a 429 ``rate_limited``, a 503 or a GET's connection error
            (default 2).
        http_client: An ``httpx.Client`` to use instead of the SDK's own (proxies, a custom transport,
            a bound local address: ``httpx.Client(transport=httpx.HTTPTransport(local_address=…))``).
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(api_key, base_url=base_url, timeout=timeout, max_retries=max_retries)
        self._own_http = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)
        self._sleep: Callable[[float], None] = time.sleep

    def close(self) -> None:
        if self._own_http:
            self._http.close()

    def __enter__(self: _T) -> _T:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, QueryValue] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        params, json_body = _query(query), _body(body)
        attempt = 0
        while True:
            try:
                resp = self._http.request(
                    method,
                    self.base_url + path,
                    params=params,
                    json=json_body,
                    headers=self._headers(),
                    timeout=self.timeout,
                )
            except httpx.TransportError as exc:
                err = self._transport_error(exc)
            else:
                failure = self._answer(resp)
                if failure is None:
                    return self._decode(resp)
                err = failure
            wait = self._retry_wait(err, attempt, method)
            if wait is None:
                raise err
            self._sleep(wait)
            attempt += 1

    def _pages(self, path: str, query: Mapping[str, QueryValue], max_pages: int | None) -> Iterator[Any]:
        q = dict(query)
        page = int(q.get("page") or 0)
        read = 0
        # A walk resumed from a cursor the caller holds: the cursor replaces the page.
        given = q.pop("cursor", None)
        cursor: str | None = given if isinstance(given, str) and given else None
        while max_pages is None or read < max_pages:
            # A page's meta.nextCursor (fixtures.list, 2026-11-23) is followed instead of a page
            # offset: it pins what was served, so a list changing between reads repeats or skips nothing.
            if cursor is None:
                q.pop("cursor", None)
                q["page"] = page
            else:
                q.pop("page", None)
                q["cursor"] = cursor
            env = self._request("GET", path, query=q)
            yield env
            read += 1
            meta = env.get("meta") if isinstance(env, dict) else None
            if not (isinstance(meta, dict) and meta.get("hasNextPage")):
                return
            next_cursor = meta.get("nextCursor")
            cursor = next_cursor if isinstance(next_cursor, str) else None
            page += 1

    def stream(
        self,
        channels: Iterable[str],
        *,
        initial_backoff: float = 1.0,
        max_backoff: float = 30.0,
        on_reconnected: Callable[[float], None] | None = None,
        connect_options: Mapping[str, Any] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> Stream:
        """The WebSocket stream of these channels (``livescores``, ``sport:football``,
        ``league:17``, ``fixture:123``, ``race:45``); iterate it for frames. Business and Enterprise plans.

        ``connect_options`` go to ``websockets.sync.client.connect`` (and from it to
        ``socket.create_connection``): ``{"source_address": ("203.0.113.7", 0)}`` binds a local address,
        ``{"proxy": …}``, ``{"additional_headers": …}``. The ticket is minted through the client's
        ``http_client``. ``on_error(exc)`` hears every failure the stream recovers from by reconnecting
        (a ticket mint answering 5xx or 429 ``rate_limited``, a connection refused); a final one —
        a ticket refused with 401, 402, 403 or 429 ``quota_exceeded``, a policy close, another protocol —
        is raised from the iteration instead."""
        from ._stream import Stream

        return Stream(
            self,
            channels,
            initial_backoff=initial_backoff,
            max_backoff=max_backoff,
            on_reconnected=on_reconnected,
            connect_options=connect_options,
            on_error=on_error,
        )


class AsyncAPIClient(_BaseClient):
    """The asyncio transport; the same options as `SyncAPIClient` (``http_client`` is an
    ``httpx.AsyncClient``). Use ``async with`` or ``await client.aclose()``."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(api_key, base_url=base_url, timeout=timeout, max_retries=max_retries)
        self._own_http = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout)
        self._sleep: Callable[[float], Any] = asyncio.sleep

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    async def __aenter__(self: _T) -> _T:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _arequest(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, QueryValue] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        params, json_body = _query(query), _body(body)
        attempt = 0
        while True:
            try:
                resp = await self._http.request(
                    method,
                    self.base_url + path,
                    params=params,
                    json=json_body,
                    headers=self._headers(),
                    timeout=self.timeout,
                )
            except httpx.TransportError as exc:
                err = self._transport_error(exc)
            else:
                failure = self._answer(resp)
                if failure is None:
                    return self._decode(resp)
                err = failure
            wait = self._retry_wait(err, attempt, method)
            if wait is None:
                raise err
            await self._sleep(wait)
            attempt += 1

    async def _apages(
        self, path: str, query: Mapping[str, QueryValue], max_pages: int | None
    ) -> AsyncIterator[Any]:
        q = dict(query)
        page = int(q.get("page") or 0)
        read = 0
        # A walk resumed from a cursor the caller holds: the cursor replaces the page.
        given = q.pop("cursor", None)
        cursor: str | None = given if isinstance(given, str) and given else None
        while max_pages is None or read < max_pages:
            # A page's meta.nextCursor (fixtures.list, 2026-11-23) is followed instead of a page
            # offset: it pins what was served, so a list changing between reads repeats or skips nothing.
            if cursor is None:
                q.pop("cursor", None)
                q["page"] = page
            else:
                q.pop("page", None)
                q["cursor"] = cursor
            env = await self._arequest("GET", path, query=q)
            yield env
            read += 1
            meta = env.get("meta") if isinstance(env, dict) else None
            if not (isinstance(meta, dict) and meta.get("hasNextPage")):
                return
            next_cursor = meta.get("nextCursor")
            cursor = next_cursor if isinstance(next_cursor, str) else None
            page += 1

    def stream(
        self,
        channels: Iterable[str],
        *,
        initial_backoff: float = 1.0,
        max_backoff: float = 30.0,
        on_reconnected: Callable[[float], None] | None = None,
        connect_options: Mapping[str, Any] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> AsyncStream:
        """The WebSocket stream of these channels; ``async for`` it for frames. Business and Enterprise
        plans. ``connect_options`` go to ``websockets.asyncio.client.connect`` (and from it to
        ``loop.create_connection``): ``{"local_addr": ("203.0.113.7", 0)}`` binds a local address."""
        from ._stream import AsyncStream

        return AsyncStream(
            self,
            channels,
            initial_backoff=initial_backoff,
            max_backoff=max_backoff,
            on_reconnected=on_reconnected,
            connect_options=connect_options,
            on_error=on_error,
        )


class SyncResource:
    """Base of the generated resource classes."""

    def __init__(self, client: SyncAPIClient) -> None:
        self._client = client


class AsyncResource:
    """Base of the generated async resource classes."""

    def __init__(self, client: AsyncAPIClient) -> None:
        self._client = client
