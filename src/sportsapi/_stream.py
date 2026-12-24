"""The WebSocket client (protocol 5): tickets, subscriptions, seq tracking, state, reconnects.

The rules are the README's ("WebSocket stream"). `StreamState` is the I/O-free part — what a
frame does to the held state and which frames to send back; `Stream` and `AsyncStream` add the
connection loop around it.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import random
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, cast

from websockets.asyncio.client import connect as aconnect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI
from websockets.sync.client import connect

from ._exceptions import (
    AuthenticationError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    SportsAPIError,
    StreamError,
)
from ._generated.types import Fixture, Odds, RaceSnapshot, ScoutScoreEntry, TrackingSnapshot, WsFrame
from ._merge import merge_odds, merge_patch, merge_tracking

if TYPE_CHECKING:
    from ._core import AsyncAPIClient, SyncAPIClient

__all__ = ["PROTOCOL_VERSION", "AsyncStream", "Stream", "StreamState"]

PROTOCOL_VERSION = 5
"""The protocol this client was written for; a ``welcome`` with another one is a `StreamError`."""

LIVE_TYPES = frozenset({"inprogress", "interrupted", "willcontinue"})
"""A list channel's fixture whose ``status.type`` is none of these after a delta leaves the set."""

TICKET_PATH = "/v2/stream/ticket"
LIMIT_BACKOFF = 30.0
"""Close 1013 (the plan's connection limit) waits at least this long."""
CLOSE_RESTART = 1012
"""Close 1012: the server is restarting (a deploy). Reconnect at once, spread over RESTART_SPREAD seconds."""
RESTART_SPREAD = 0.25
MAX_FRAME = 64 * 1024 * 1024
"""A ``livescores`` snapshot of a busy evening is several MB."""
DEFAULT_HEARTBEAT = 30.0
"""The server's heartbeat in seconds until a ``welcome`` names it (``heartbeatMs``); the server
sends a ``ping`` frame each one."""
SILENT_HEARTBEATS = 2.5
"""A connection that brought nothing (not even the server's ``ping``) for this many heartbeats is
dead: a network change or a sleep can leave a socket the server dropped long ago with no close ever
arriving (2026-11-14)."""
RESYNC_RETRY = 10.0
"""An unanswered ``resync`` is sent again with the channel's next frame after this many seconds."""


log = logging.getLogger("sportsapi")

_FATAL_TICKET = (AuthenticationError, PaymentRequiredError, PermissionDeniedError)
"""A ticket mint refused with one of these ends the stream: no reconnect would get another answer."""


def _ticket_fatal(err: SportsAPIError) -> bool:
    """401, 402, 403, or a 429 ``quota_exceeded`` / ``export_limit`` (a quota resets in hours)."""
    if isinstance(err, _FATAL_TICKET):
        return True
    return isinstance(err, RateLimitError) and err.code in ("quota_exceeded", "export_limit")


def _parse(raw: Any) -> Any:
    """A frame's JSON, or None (logged) for one that is not JSON: one bad frame never ends the stream."""
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        log.warning("sportsapi stream: skipped a frame that is not JSON: %.200r", raw)
        return None


def _heartbeat_of(welcome: Any) -> float:
    """The heartbeat a ``welcome`` announces, in seconds, else `DEFAULT_HEARTBEAT`."""
    ms = welcome.get("heartbeatMs") if isinstance(welcome, dict) else None
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return float(ms) / 1000.0
    return DEFAULT_HEARTBEAT


def _kind(channel: str) -> str:
    if channel == "livescores" or channel.startswith(("sport:", "league:", "team:")):
        return "list"
    if channel.startswith("fixture:"):
        return "fixture"
    if channel.startswith("race:"):
        return "race"
    if channel.startswith("odds:"):
        return "odds"
    if channel.startswith("tracking:"):
        return "tracking"
    if channel == "scoutScores" or channel.startswith("scoutScore:"):
        return "scout"
    return "other"


# The tracking:{id} frames merged into the held snapshot (rallyEvent since 2026-12-12).
_TRACKING_FRAMES = ("ball", "trackedEvent", "timelineEvent", "trackingStatus", "scoutSpots", "rallyEvent")


class StreamState:
    """What the stream holds: the channels, each channel's last seq and its data."""

    def __init__(self, channels: Iterable[str]) -> None:
        self.channels: list[str] = []
        self.last_seq: dict[str, int] = {}
        self._lists: dict[str, dict[int, dict[str, Any]]] = {}
        self._single: dict[str, dict[str, Any] | None] = {}
        # A channel whose state misses something until its next full state: the last seq before that,
        # and when its resync was sent.
        self._gaps: dict[str, tuple[int | None, float]] = {}
        for ch in channels:
            self.add(ch)

    def add(self, channel: str) -> bool:
        """Track a channel; False when it already was."""
        if channel in self.channels:
            return False
        self.channels.append(channel)
        return True

    def remove(self, channel: str) -> bool:
        if channel not in self.channels:
            return False
        self.channels.remove(channel)
        self.last_seq.pop(channel, None)
        self._lists.pop(channel, None)
        self._single.pop(channel, None)
        self._gaps.pop(channel, None)
        return True

    def subscribe_frame(self, channel: str) -> dict[str, Any]:
        frame: dict[str, Any] = {"type": "subscribe", "channel": channel}
        if channel in self.last_seq:
            frame["lastSeq"] = self.last_seq[channel]
        return frame

    def subscribe_frames(self) -> list[dict[str, Any]]:
        """Every channel's subscribe for a new connection, with ``lastSeq`` where one is held.

        A channel with a gap no full state has closed yet resumes from before it, so that the replay
        brings the missed frames too.
        """
        for channel, (resume, _) in self._gaps.items():
            if resume is None:
                self.last_seq.pop(channel, None)
            else:
                self.last_seq[channel] = resume
        self._gaps.clear()
        return [self.subscribe_frame(ch) for ch in self.channels]

    def fixtures(self, channel: str) -> dict[int, dict[str, Any]]:
        return self._lists.get(channel, {})

    def single(self, channel: str) -> dict[str, Any] | None:
        return self._single.get(channel)

    def handle(self, frame: Any) -> list[dict[str, Any]]:
        """Apply one server frame; returns the frames to send back (a ``resync`` on a seq gap)."""
        if not isinstance(frame, dict):
            return []
        channel, seq, kind = frame.get("channel"), frame.get("seq"), frame.get("type")
        if not isinstance(channel, str) or channel not in self.channels:
            return []
        if isinstance(kind, str) and kind.lower().endswith("snapshot"):
            self._gaps.pop(channel, None)
        if not isinstance(seq, int):
            # The scout channels' state carries no seq (the ``subscribed`` frame just before it gave it).
            if kind == "scoutSnapshot":
                self._apply(channel, kind, frame)
            return []
        out: list[dict[str, Any]] = []
        if kind not in ("snapshot", "subscribed"):
            last = self.last_seq.get(channel)
            # The source brought a removed fixture back (since 2026-12-16). A list gets it again in its
            # ``fixture`` frame; a fixture channel holds None, which deltas cannot merge into, so it needs
            # its full state.
            restored = kind == "restored" and _kind(channel) == "fixture"
            if restored or channel in self._gaps or (last is not None and seq != last + 1):
                out = self._need_state(channel, last)
        self.last_seq[channel] = seq
        self._apply(channel, kind, frame)
        return out

    def _need_state(self, channel: str, last: int | None) -> list[dict[str, Any]]:
        """Ask for the channel's full state; one request at a time, again when it stays unanswered."""
        now = time.monotonic()
        gap = self._gaps.get(channel)
        if gap is not None and now - gap[1] < RESYNC_RETRY:
            return []
        self._gaps[channel] = (last if gap is None else gap[0], now)
        return [{"type": "resync", "channel": channel}]

    def _apply(self, channel: str, kind: Any, frame: dict[str, Any]) -> None:
        ck = _kind(channel)
        if ck == "list":
            held = self._lists.setdefault(channel, {})
            if kind == "snapshot":
                held.clear()
                for f in frame.get("data") or []:
                    if isinstance(f, dict) and isinstance(f.get("id"), int):
                        held[f["id"]] = copy.deepcopy(f)
            elif kind == "fixture" and isinstance(frame.get("data"), dict):
                held[frame["id"]] = copy.deepcopy(frame["data"])
            elif kind == "removed" and isinstance(frame.get("id"), int):
                # The source deleted the fixture (since 2026-12-14): it leaves the set.
                held.pop(frame["id"], None)
            elif kind == "delta" and frame.get("id") in held and isinstance(frame.get("changes"), dict):
                fixture = merge_patch(held[frame["id"]], frame["changes"])
                status = fixture.get("status")
                if isinstance(status, dict) and status.get("type") not in LIVE_TYPES:
                    del held[frame["id"]]
        elif ck == "scout":
            # scoutScores / scoutScore:{id} (Business and Enterprise, since 2026-12-16):
            # one entry per fixture by id.
            entries = self._lists.setdefault(channel, {})
            if kind == "scoutSnapshot":
                entries.clear()
                data = frame.get("data")
                for e in data if isinstance(data, list) else [data] if isinstance(data, dict) else []:
                    if isinstance(e, dict) and isinstance(e.get("id"), int):
                        entries[e["id"]] = copy.deepcopy(e)
            elif kind == "scoutScore" and isinstance(frame.get("id"), int):
                if frame.get("scoutScore") is None:
                    entries.pop(frame["id"], None)
                else:
                    entries[frame["id"]] = {
                        "id": frame["id"],
                        "sport": frame.get("sport"),
                        "scoutScore": copy.deepcopy(frame["scoutScore"]),
                    }
        elif ck == "fixture":
            if kind == "snapshot":
                data = frame.get("data")
                self._single[channel] = copy.deepcopy(data) if isinstance(data, dict) else None
            elif kind == "removed":
                # The source deleted the fixture: the channel holds nothing (as a snapshot of null).
                self._single[channel] = None
            elif kind == "delta" and isinstance(frame.get("changes"), dict):
                held_one = self._single.get(channel)
                if held_one is not None:
                    merge_patch(held_one, frame["changes"])
        elif ck == "race":
            if kind == "snapshot":
                data = frame.get("data")
                self._single[channel] = copy.deepcopy(data) if isinstance(data, dict) else None
            else:
                snap = self._single.get(channel)
                if snap is None:
                    return
                if kind == "race":
                    snap["race"] = copy.deepcopy(frame.get("data"))
                elif kind == "raceSessions":
                    snap["sessions"] = copy.deepcopy(frame.get("sessions"))
                elif kind == "raceResults":
                    snap["session"] = copy.deepcopy(frame.get("session"))
                    snap["results"] = copy.deepcopy(frame.get("results"))
        elif ck == "odds":
            if kind == "snapshot":
                data = frame.get("data")
                self._single[channel] = copy.deepcopy(data) if isinstance(data, dict) else None
            elif kind == "odds":
                held_odds = self._single.get(channel)
                if held_odds is not None:
                    merge_odds(held_odds, frame)
        elif ck == "tracking":
            if kind == "snapshot":
                data = frame.get("data")
                self._single[channel] = copy.deepcopy(data) if isinstance(data, dict) else None
            elif kind in _TRACKING_FRAMES and channel not in self._gaps:
                # Its lists are in arrival order: after a gap they wait for the full state (or the replay).
                held_tracking = self._single.get(channel)
                if held_tracking is not None:
                    merge_tracking(held_tracking, frame)


def _welcome(raw: Any) -> WsFrame:
    frame = _parse(raw)
    if not isinstance(frame, dict) or frame.get("type") != "welcome":
        raise StreamError(f"expected a welcome frame, got {str(raw)[:200]}")
    if frame.get("protocol") != PROTOCOL_VERSION:
        raise StreamError(
            f"server speaks WebSocket protocol {frame.get('protocol')}; "
            f"this SDK speaks {PROTOCOL_VERSION} — update it"
        )
    return cast("WsFrame", frame)


def _fatal_close(code: int | None, reason: str | None) -> StreamError | None:
    """Close 1008 for any reason but an invalid ticket (key revoked, account inactive, plan changed)."""
    if code == 1008 and reason != "invalid ticket":
        return StreamError(
            f"stream closed by the server: {reason or 'policy violation'}",
            close_code=code,
            close_reason=reason,
        )
    return None


class _Common:
    def __init__(
        self,
        channels: Iterable[str],
        initial_backoff: float,
        max_backoff: float,
        on_reconnected: Callable[[float], None] | None = None,
        connect_options: Mapping[str, Any] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self._state = StreamState(channels)
        self._on_error = on_error
        self._connect_options = dict(connect_options or {})
        self._closed = False
        self._on_reconnected = on_reconnected
        self._welcomed = False
        self._down_since: float | None = None
        self._initial_backoff = initial_backoff
        self._max_backoff = max_backoff
        self._limit_backoff = LIMIT_BACKOFF
        self._random: Callable[[float, float], float] = random.uniform
        self._lock = threading.Lock()

    def _backoff(self, failures: int) -> float:
        return min(self._initial_backoff * 2.0**failures, self._max_backoff) * self._random(0.7, 1.3)

    def _reconnect_delay(self, code: int | None, failures: int, silent: bool = False) -> float:
        """The wait before the next connection: none to speak of after a 1012 that followed a ``welcome``
        (a server restarting; once — a connection closed again before its welcome backs off), none after
        a connection that had its ``welcome`` went silent, at least `LIMIT_BACKOFF` after a 1013, the
        backoff otherwise."""
        if silent and failures == 0:
            return 0.0
        if code == CLOSE_RESTART and failures == 0:
            return self._random(0.0, RESTART_SPREAD)
        delay = self._backoff(failures)
        return max(delay, self._limit_backoff) if code == 1013 else delay

    @staticmethod
    def _silence(heartbeat: float) -> float:
        """How long a connection may bring nothing before it is dropped as dead."""
        return heartbeat * SILENT_HEARTBEATS

    def _welcome_done(self) -> None:
        """A ``welcome`` was handled and every channel subscribed: after a drop, tell ``on_reconnected``."""
        if self._welcomed and self._on_reconnected is not None:
            down = 0.0 if self._down_since is None else time.monotonic() - self._down_since
            self._on_reconnected(down)
        self._welcomed = True
        self._down_since = None

    def _report(self, err: Exception) -> None:
        """A failure the stream recovers from by reconnecting: handed to ``on_error``, else logged."""
        if self._on_error is not None:
            self._on_error(err)
        else:
            log.info("sportsapi stream: reconnecting after %s", err)

    def _connection_ended(self, had_welcome: bool) -> None:
        if had_welcome and self._down_since is None:
            self._down_since = time.monotonic()

    @property
    def channels(self) -> list[str]:
        """The channels subscribed (or to subscribe on the next connection)."""
        with self._lock:
            return list(self._state.channels)

    @property
    def last_seq(self) -> dict[str, int]:
        """Each channel's last seq received (after a gap, a reconnect resumes from before it)."""
        with self._lock:
            return dict(self._state.last_seq)

    def fixtures(self, channel: str = "livescores") -> dict[int, Fixture]:
        """The in-progress fixtures of a list channel by id.

        List channels: ``livescores``, ``sport:…``, ``league:…``, ``team:…``.
        """
        with self._lock:
            return cast("dict[int, Fixture]", copy.deepcopy(self._state.fixtures(channel)))

    def scout_scores(self, channel: str = "scoutScores") -> dict[int, ScoutScoreEntry]:
        """The scout scores of the ``scoutScores`` or ``scoutScore:{id}`` channel by fixture id
        (Business and Enterprise, since 2026-12-16): the fastest available score from the live scout feed; may
        rarely be corrected (about 0.3 % of points); the canonical score fields remain authoritative."""
        with self._lock:
            return cast("dict[int, ScoutScoreEntry]", copy.deepcopy(self._state.fixtures(channel)))

    def fixture(self, fixture_id: int) -> Fixture | None:
        """The fixture of the ``fixture:{id}`` channel, deltas merged."""
        with self._lock:
            return cast("Fixture | None", copy.deepcopy(self._state.single(f"fixture:{fixture_id}")))

    def race(self, race_id: int) -> RaceSnapshot | None:
        """The ``RaceSnapshot`` of the ``race:{id}`` channel, kept current."""
        with self._lock:
            return cast("RaceSnapshot | None", copy.deepcopy(self._state.single(f"race:{race_id}")))

    def odds(self, fixture_id: int) -> Odds | None:
        """The betting odds of the ``odds:{id}`` channel (Business and Enterprise, since 2026-11-04),
        merged by key."""
        with self._lock:
            return cast("Odds | None", copy.deepcopy(self._state.single(f"odds:{fixture_id}")))

    def tracking(self, fixture_id: int) -> TrackingSnapshot | None:
        """The ``tracking:{id}`` channel (Enterprise, since 2026-11-12): the snapshot with every later
        ``ball`` frame appended, ``trackedEvent`` added by key, ``timelineEvent`` upserted or removed
        by key in ``timeline`` (since 2026-11-13) and ``trackingStatus`` applied."""
        with self._lock:
            return cast(
                "TrackingSnapshot | None", copy.deepcopy(self._state.single(f"tracking:{fixture_id}"))
            )

    @staticmethod
    def _ticket_url(answer: Any) -> str:
        try:
            return str(answer["data"]["url"])
        except (KeyError, TypeError) as exc:
            raise SportsAPIError(f"unexpected ticket answer: {str(answer)[:200]}") from exc


class Stream(_Common):
    """A WebSocket stream; iterate it for frames (`WsFrame` dicts, as received).

    It reconnects by itself (a fresh ticket, then every channel again with its ``lastSeq``) — also,
    at once, when the connection brought nothing for 2.5 server heartbeats (dead without a close: a
    network change, a sleep). After a reconnect it calls ``on_reconnected(seconds_down)``: read REST
    again for what you show, frames sent while it was down are replayed only on plans with replay. It
    ends with an error only for good: a `StreamError` when the server closed it for a policy reason
    or speaks another protocol, the API error when the ticket mint was refused for good
    (`AuthenticationError`, `PaymentRequiredError`, `PermissionDeniedError`, a `RateLimitError`
    ``quota_exceeded``). Failures it recovers from go to ``on_error`` (else the ``sportsapi``
    logger); a frame that is not JSON is skipped and logged. `close()` — from any thread — ends the
    iteration. Read the merged state with `fixtures()`,
    `fixture()`, `race()`, `odds()`, `tracking()`.
    """

    def __init__(
        self,
        client: SyncAPIClient,
        channels: Iterable[str],
        *,
        initial_backoff: float = 1.0,
        max_backoff: float = 30.0,
        on_reconnected: Callable[[float], None] | None = None,
        connect_options: Mapping[str, Any] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        super().__init__(channels, initial_backoff, max_backoff, on_reconnected, connect_options, on_error)
        self._client = client
        self._ws: Any = None
        self._sleep: Callable[[float], None] = time.sleep

    def _send(self, frame: dict[str, Any]) -> None:
        ws = self._ws
        if ws is not None:
            try:
                ws.send(json.dumps(frame))
            except ConnectionClosed:
                pass  # the loop reconnects and subscribes everything again

    def subscribe(self, channel: str) -> None:
        with self._lock:
            added = self._state.add(channel)
            frame = self._state.subscribe_frame(channel)
            ws = self._ws
        if added and ws is not None:
            self._send(frame)

    def unsubscribe(self, channel: str) -> None:
        with self._lock:
            removed = self._state.remove(channel)
        if removed:
            self._send({"type": "unsubscribe", "channel": channel})

    def close(self) -> None:
        self._closed = True
        ws = self._ws
        if ws is not None:
            ws.close()

    def __enter__(self) -> Stream:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __iter__(self) -> Iterator[WsFrame]:
        failures = 0
        while not self._closed:
            code: int | None = None
            reason: str | None = None
            silent = False
            welcomed = False
            try:
                url = self._ticket_url(self._client._request("POST", TICKET_PATH))
            except SportsAPIError as err:
                if _ticket_fatal(err):
                    raise
                self._report(err)
                url = None
            if url is not None:
                try:
                    with connect(
                        url, open_timeout=self._client.timeout, max_size=MAX_FRAME, **self._connect_options
                    ) as ws:
                        welcome = _welcome(ws.recv(timeout=self._silence(DEFAULT_HEARTBEAT)))
                        silence = self._silence(_heartbeat_of(welcome))
                        welcomed = True
                        failures = 0
                        yield welcome
                        # A subscribe() before this point only adds to the state: the channels
                        # all go out here, once (self._ws is unset until then).
                        with self._lock:
                            subs = self._state.subscribe_frames()
                            self._ws = ws
                        for f in subs:
                            ws.send(json.dumps(f))
                        self._welcome_done()
                        if self._closed:
                            ws.close()
                        while True:
                            try:
                                raw = ws.recv(timeout=silence)
                            except TimeoutError:
                                # Silent for 2.5 heartbeats: dead without a close. Drop it, connect again.
                                silent = True
                                ws.close()
                                break
                            frame = _parse(raw)
                            if frame is None:
                                continue
                            with self._lock:
                                replies = self._state.handle(frame)
                            for r in replies:
                                ws.send(json.dumps(r))
                            yield cast("WsFrame", frame)
                        if not silent:
                            code, reason = ws.close_code, ws.close_reason
                except ConnectionClosed as exc:
                    code = exc.rcvd.code if exc.rcvd else None
                    reason = exc.rcvd.reason if exc.rcvd else None
                except (OSError, InvalidHandshake, InvalidURI, TimeoutError) as exc:
                    self._report(exc)
                finally:
                    self._ws = None
                    self._connection_ended(welcomed)
            if self._closed:
                return
            fatal = _fatal_close(code, reason)
            if fatal:
                raise fatal
            delay = self._reconnect_delay(code, failures, silent)
            failures += 1
            self._sleep(delay)


class AsyncStream(_Common):
    """The asyncio stream: ``async for frame in client.stream([...])``; otherwise like `Stream`
    (``subscribe`` / ``unsubscribe`` / ``close`` are coroutines)."""

    def __init__(
        self,
        client: AsyncAPIClient,
        channels: Iterable[str],
        *,
        initial_backoff: float = 1.0,
        max_backoff: float = 30.0,
        on_reconnected: Callable[[float], None] | None = None,
        connect_options: Mapping[str, Any] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        super().__init__(channels, initial_backoff, max_backoff, on_reconnected, connect_options, on_error)
        self._client = client
        self._ws: Any = None
        self._sleep: Callable[[float], Any] = _asleep

    async def _send(self, frame: dict[str, Any]) -> None:
        ws = self._ws
        if ws is not None:
            try:
                await ws.send(json.dumps(frame))
            except ConnectionClosed:
                pass  # the loop reconnects and subscribes everything again

    async def subscribe(self, channel: str) -> None:
        with self._lock:
            added = self._state.add(channel)
            frame = self._state.subscribe_frame(channel)
        if added:
            await self._send(frame)

    async def unsubscribe(self, channel: str) -> None:
        with self._lock:
            removed = self._state.remove(channel)
        if removed:
            await self._send({"type": "unsubscribe", "channel": channel})

    async def close(self) -> None:
        self._closed = True
        ws = self._ws
        if ws is not None:
            await ws.close()

    async def __aenter__(self) -> AsyncStream:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def __aiter__(self) -> AsyncIterator[WsFrame]:
        failures = 0
        while not self._closed:
            code: int | None = None
            reason: str | None = None
            silent = False
            welcomed = False
            try:
                url = self._ticket_url(await self._client._arequest("POST", TICKET_PATH))
            except SportsAPIError as err:
                if _ticket_fatal(err):
                    raise
                self._report(err)
                url = None
            if url is not None:
                try:
                    async with aconnect(
                        url, open_timeout=self._client.timeout, max_size=MAX_FRAME, **self._connect_options
                    ) as ws:
                        welcome = _welcome(
                            await asyncio.wait_for(ws.recv(), self._silence(DEFAULT_HEARTBEAT))
                        )
                        silence = self._silence(_heartbeat_of(welcome))
                        welcomed = True
                        failures = 0
                        yield welcome
                        with self._lock:
                            subs = self._state.subscribe_frames()
                            self._ws = ws
                        for f in subs:
                            await ws.send(json.dumps(f))
                        self._welcome_done()
                        if self._closed:
                            await ws.close()
                        while True:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), silence)
                            except (asyncio.TimeoutError, TimeoutError):
                                # Silent for 2.5 heartbeats: dead without a close. Drop it, connect again.
                                silent = True
                                await ws.close()
                                break
                            frame = _parse(raw)
                            if frame is None:
                                continue
                            with self._lock:
                                replies = self._state.handle(frame)
                            for r in replies:
                                await ws.send(json.dumps(r))
                            yield cast("WsFrame", frame)
                        if not silent:
                            code, reason = ws.close_code, ws.close_reason
                except ConnectionClosed as exc:
                    code = exc.rcvd.code if exc.rcvd else None
                    reason = exc.rcvd.reason if exc.rcvd else None
                except (OSError, InvalidHandshake, InvalidURI, asyncio.TimeoutError, TimeoutError) as exc:
                    self._report(exc)
                finally:
                    self._ws = None
                    self._connection_ended(welcomed)
            if self._closed:
                return
            fatal = _fatal_close(code, reason)
            if fatal:
                raise fatal
            delay = self._reconnect_delay(code, failures, silent)
            failures += 1
            await self._sleep(delay)


async def _asleep(seconds: float) -> None:
    await asyncio.sleep(seconds)
