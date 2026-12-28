from __future__ import annotations

import asyncio
import itertools
import time
from typing import Any

import httpx
import pytest
import respx

from sportsapi import (
    AsyncSportsAPI,
    PermissionDeniedError,
    RateLimitError,
    SportsAPI,
    SportsAPIError,
    StreamError,
)
from sportsapi._stream import RESTART_SPREAD, StreamState

from .conftest import BASE
from .wsfake import WELCOME, Conn, FakeServer


def fx(i: int, status: str = "inprogress", score: int = 0) -> dict[str, Any]:
    return {
        "id": i,
        "sport": "football",
        "status": {"type": status},
        "homeScore": {"current": score, "periods": {}},
    }


def snapshot(channel: str, seq: int, data: Any) -> dict[str, Any]:
    return {"type": "snapshot", "channel": channel, "seq": seq, "ts": 1, "data": data}


def subscribed(channel: str, seq: int) -> dict[str, Any]:
    return {"type": "subscribed", "channel": channel, "seq": seq, "ts": 1, "replayed": 0}


def scout_snapshot(channel: str, data: Any) -> dict[str, Any]:
    return {"type": "scoutSnapshot", "channel": channel, "ts": 1, "data": data}


def delta(channel: str, seq: int, i: int, changes: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "delta",
        "channel": channel,
        "seq": seq,
        "ts": 1,
        "id": i,
        "sport": "football",
        "changes": changes,
    }


def mock_tickets(server: FakeServer) -> respx.Route:
    counter = itertools.count()

    def answer(_: httpx.Request) -> httpx.Response:
        n = next(counter)
        return httpx.Response(
            200, json={"data": {"ticket": f"t{n}", "url": server.url(n), "expiresInSeconds": 30}}
        )

    return respx.post(f"{BASE}/v2/stream/ticket").mock(side_effect=answer)


# --- the state machine, without I/O ---


def test_state_list_channel_snapshot_fixture_delta_leave() -> None:
    s = StreamState(["livescores"])
    assert s.subscribe_frames() == [{"type": "subscribe", "channel": "livescores"}]
    s.handle(snapshot("livescores", 10, [fx(1), fx(2)]))
    s.handle({"type": "fixture", "channel": "livescores", "seq": 11, "ts": 1, "id": 3, "data": fx(3)})
    s.handle(delta("livescores", 12, 1, {"homeScore": {"current": 1, "periods": {"period1": 1}}}))
    s.handle(delta("livescores", 13, 2, {"status": {"type": "finished"}, "clock": None}))
    s.handle(delta("livescores", 14, 99, {"homeScore": {"current": 5}}))  # not held: ignored
    held = s.fixtures("livescores")
    assert sorted(held) == [1, 3]
    assert held[1]["homeScore"] == {"current": 1, "periods": {"period1": 1}}
    assert s.subscribe_frames() == [{"type": "subscribe", "channel": "livescores", "lastSeq": 14}]


def test_state_removed_frame_drops_the_fixture() -> None:
    # The source deleted the fixture (2026-12-14): it leaves the list; its fixture channel holds nothing.
    s = StreamState(["livescores", "fixture:2"])
    s.handle(snapshot("livescores", 10, [fx(1), fx(2)]))
    s.handle(snapshot("fixture:2", 5, fx(2)))
    removed = {"type": "removed", "ts": 1, "id": 2, "sport": "football", "reason": "source_removed"}
    assert s.handle({**removed, "channel": "livescores", "seq": 11}) == []
    assert s.handle({**removed, "channel": "fixture:2", "seq": 6}) == []
    assert sorted(s.fixtures("livescores")) == [1]
    assert s.single("fixture:2") is None


def test_state_restored_frame_rebuilds_the_fixture() -> None:
    # The source brought it back (2026-12-16): a fixture channel resyncs; a list waits for its fixture frame.
    s = StreamState(["livescores", "fixture:2"])
    s.handle(snapshot("livescores", 10, [fx(1), fx(2)]))
    s.handle(snapshot("fixture:2", 5, fx(2)))
    removed = {"type": "removed", "ts": 1, "id": 2, "sport": "football", "reason": "source_removed"}
    s.handle({**removed, "channel": "livescores", "seq": 11})
    s.handle({**removed, "channel": "fixture:2", "seq": 6})
    restored = {"type": "restored", "ts": 1, "id": 2, "sport": "football"}
    assert s.handle({**restored, "channel": "livescores", "seq": 12}) == []
    assert s.handle({**restored, "channel": "fixture:2", "seq": 7}) == [
        {"type": "resync", "channel": "fixture:2"}
    ]
    s.handle(snapshot("fixture:2", 8, fx(2)))
    s.handle(
        {
            "type": "fixture",
            "channel": "livescores",
            "seq": 13,
            "ts": 1,
            "id": 2,
            "sport": "football",
            "data": fx(2),
        }
    )
    assert sorted(s.fixtures("livescores")) == [1, 2]
    single = s.single("fixture:2")
    assert single is not None
    assert single["id"] == 2


def test_state_team_channel_is_a_list() -> None:
    # team:{id} (2026-11-04) holds fixtures like league:{id}.
    s = StreamState(["team:42"])
    s.handle(snapshot("team:42", 10, [fx(1)]))
    s.handle({"type": "fixture", "channel": "team:42", "seq": 11, "ts": 1, "id": 2, "data": fx(2)})
    s.handle(delta("team:42", 12, 1, {"lineupsConfirmed": True}))
    held = s.fixtures("team:42")
    assert sorted(held) == [1, 2]
    assert held[1]["lineupsConfirmed"] is True


def test_state_seq_gap_asks_for_one_resync() -> None:
    s = StreamState(["sport:tennis"])
    s.handle(snapshot("sport:tennis", 10, []))
    assert s.handle(delta("sport:tennis", 12, 1, {})) == [{"type": "resync", "channel": "sport:tennis"}]
    assert s.handle(delta("sport:tennis", 14, 1, {})) == []  # already resyncing
    s.handle(snapshot("sport:tennis", 20, []))
    assert s.handle(delta("sport:tennis", 22, 1, {})) == [{"type": "resync", "channel": "sport:tennis"}]


def test_state_resumes_from_before_an_unhealed_gap() -> None:
    # 11 never arrived and the connection died before the resync was answered (2026-12-24).
    s = StreamState(["fixture:7"])
    s.handle(snapshot("fixture:7", 10, {**fx(7), "awayScore": {"current": 0}}))
    assert s.handle(delta("fixture:7", 12, 7, {"homeScore": {"current": 1}})) != []
    assert s.handle(delta("fixture:7", 13, 7, {"homeScore": {"current": 2}})) == []
    assert s.subscribe_frames() == [{"type": "subscribe", "channel": "fixture:7", "lastSeq": 10}]
    # The replay is no gap, and it fills the hole.
    assert s.handle(delta("fixture:7", 11, 7, {"awayScore": {"current": 1}})) == []
    assert s.handle(delta("fixture:7", 12, 7, {"homeScore": {"current": 1}})) == []
    assert s.handle(delta("fixture:7", 13, 7, {"homeScore": {"current": 2}})) == []
    held = s.single("fixture:7")
    assert held is not None
    assert (held["homeScore"]["current"], held["awayScore"]["current"]) == (2, 1)
    assert s.subscribe_frames() == [{"type": "subscribe", "channel": "fixture:7", "lastSeq": 13}]


def test_state_resumes_a_restored_fixture_cut_off_before_its_snapshot() -> None:
    s = StreamState(["fixture:2"])
    s.handle(snapshot("fixture:2", 5, None))
    restored = {"type": "restored", "channel": "fixture:2", "seq": 6, "ts": 1, "id": 2, "sport": "football"}
    assert s.handle(restored) == [{"type": "resync", "channel": "fixture:2"}]
    assert s.subscribe_frames() == [{"type": "subscribe", "channel": "fixture:2", "lastSeq": 5}]
    assert s.handle(restored) == [{"type": "resync", "channel": "fixture:2"}]


def test_state_asks_again_when_a_resync_stays_unanswered(monkeypatch: pytest.MonkeyPatch) -> None:
    s = StreamState(["tracking:7"])
    empty: dict[str, Any] = {"fixtureId": 7, "tracking": None, "ball": [], "events": []}
    ball = {"type": "ball", "channel": "tracking:7", "ts": 1, "id": 7, "sport": "tennis"}
    s.handle(snapshot("tracking:7", 1, empty))
    asked = [{"type": "resync", "channel": "tracking:7"}]
    assert s.handle({**ball, "seq": 3, "frame": {"x": 3}}) == asked
    later = time.monotonic() + 11
    monkeypatch.setattr("sportsapi._stream.time.monotonic", lambda: later)
    assert s.handle({**ball, "seq": 4, "frame": {"x": 4}}) == asked
    held = s.single("tracking:7")
    assert held is not None
    assert held["ball"] == []  # in arrival order: waits for the snapshot
    s.handle(snapshot("tracking:7", 4, {**empty, "ball": [{"x": 2}, {"x": 3}, {"x": 4}]}))
    s.handle({**ball, "seq": 5, "frame": {"x": 5}})
    held = s.single("tracking:7")
    assert held is not None
    assert [b["x"] for b in held["ball"]] == [2, 3, 4, 5]


def test_state_odds_channel_merges_by_market_key() -> None:
    s = StreamState(["odds:7"])
    s.handle(
        snapshot(
            "odds:7",
            5,
            {"fixtureId": 7, "updatedAt": "t0", "markets": [{"key": "winner"}, {"key": "total:2.5"}]},
        )
    )
    s.handle(
        {
            "type": "odds",
            "channel": "odds:7",
            "seq": 6,
            "ts": 1,
            "id": 7,
            "sport": "football",
            "updatedAt": "t1",
            "markets": [{"key": "winner", "suspended": True}, {"key": "winner:live"}],
            "removed": ["total:2.5"],
        }
    )
    assert s.single("odds:7") == {
        "fixtureId": 7,
        "updatedAt": "t1",
        "markets": [{"key": "winner", "suspended": True}, {"key": "winner:live"}],
    }


def test_state_scout_channels_keep_one_entry_per_fixture() -> None:
    s = StreamState(["scoutScores", "scoutScore:7"])
    score = {
        "home": {"current": 0, "period": 3, "point": "30"},
        "away": {"current": 0, "period": 2, "point": "40"},
    }
    # The state: ``subscribed`` gives the seq, a seq-less ``scoutSnapshot`` the values (2026-12-16).
    s.handle(subscribed("scoutScores", 3))
    s.handle(
        scout_snapshot(
            "scoutScores",
            [
                {"id": 7, "sport": "tennis", "scoutScore": score},
                {"id": 8, "sport": "tennis", "scoutScore": score},
            ],
        )
    )
    s.handle(subscribed("scoutScore:7", 9))
    s.handle(scout_snapshot("scoutScore:7", {"id": 7, "sport": "tennis", "scoutScore": score}))
    later = {**score, "home": {"current": 0, "period": 3, "point": "40"}}
    frame = {"type": "scoutScore", "ts": 1, "id": 7, "sport": "tennis", "scoutScore": later}
    assert s.handle({**frame, "channel": "scoutScores", "seq": 4}) == []
    assert s.handle({**frame, "channel": "scoutScores", "seq": 5, "id": 8, "scoutScore": None}) == []
    assert s.handle({**frame, "channel": "scoutScore:7", "seq": 10}) == []
    assert s.fixtures("scoutScores") == {7: {"id": 7, "sport": "tennis", "scoutScore": later}}
    assert s.fixtures("scoutScore:7") == {7: {"id": 7, "sport": "tennis", "scoutScore": later}}
    # A gap: one resync, answered by subscribed + scoutSnapshot; the frames then count on without another.
    gap = {**frame, "channel": "scoutScores", "seq": 8}
    assert s.handle(gap) == [{"type": "resync", "channel": "scoutScores"}]
    assert s.handle(subscribed("scoutScores", 8)) == []
    assert s.handle(scout_snapshot("scoutScores", [{"id": 9, "sport": "tennis", "scoutScore": score}])) == []
    assert s.handle({**frame, "channel": "scoutScores", "seq": 9, "id": 9}) == []
    assert s.fixtures("scoutScores") == {9: {"id": 9, "sport": "tennis", "scoutScore": later}}
    assert s.last_seq["scoutScores"] == 9


def test_state_tracking_channel_appends_ball_and_events_by_key() -> None:
    s = StreamState(["tracking:7"])
    summary = {"fixtureId": 7, "sport": "tennis", "final": False, "complete": False}
    s.handle(
        snapshot(
            "tracking:7", 1, {"fixtureId": 7, "tracking": summary, "ball": [], "events": [{"key": "e1"}]}
        )
    )
    head = {"channel": "tracking:7", "ts": 1, "id": 7, "sport": "tennis"}
    out = s.handle({"type": "ball", **head, "seq": 2, "frame": {"at": "t1", "x": 1, "y": 2}})
    s.handle({"type": "trackedEvent", **head, "seq": 3, "event": {"key": "e2"}})
    s.handle({"type": "trackedEvent", **head, "seq": 4, "event": {"key": "e1", "type": "point"}})
    s.handle({"type": "trackingStatus", **head, "seq": 5, "final": True, "complete": False})
    assert out == []
    assert s.single("tracking:7") == {
        "fixtureId": 7,
        "tracking": {**summary, "final": True},
        "ball": [{"at": "t1", "x": 1, "y": 2}],
        "events": [{"key": "e1", "type": "point"}, {"key": "e2"}],
    }
    assert s.last_seq["tracking:7"] == 5


def test_state_tracking_channel_keeps_the_timeline_by_key() -> None:
    s = StreamState(["tracking:8"])
    data = {"fixtureId": 8, "tracking": None, "ball": [], "events": [], "timeline": [{"key": "t1"}]}
    s.handle(snapshot("tracking:8", 1, data))
    head = {"channel": "tracking:8", "ts": 1, "id": 8, "sport": "darts"}
    s.handle({"type": "timelineEvent", **head, "seq": 2, "op": "upsert", "key": "t2", "event": {"key": "t2"}})
    s.handle({"type": "timelineEvent", **head, "seq": 3, "op": "remove", "key": "t1", "event": None})
    held = s.single("tracking:8")
    assert held is not None
    assert held["timeline"] == [{"key": "t2"}]
    assert s.last_seq["tracking:8"] == 3


def test_state_fixture_and_race_channels() -> None:
    s = StreamState(["fixture:5", "race:9"])
    s.handle(snapshot("fixture:5", 1, fx(5)))
    s.handle(delta("fixture:5", 2, 5, {"status": {"type": "finished"}}))
    assert s.single("fixture:5") == {**fx(5), "status": {"type": "finished"}}  # never leaves
    s.handle(snapshot("race:9", 1, {"race": {"id": 9}, "sessions": [], "session": None, "results": []}))
    s.handle(
        {"type": "race", "channel": "race:9", "seq": 2, "ts": 1, "id": 9, "data": {"id": 9, "name": "GP"}}
    )
    s.handle(
        {
            "type": "raceResults",
            "channel": "race:9",
            "seq": 3,
            "ts": 1,
            "id": 9,
            "session": {"id": 4},
            "results": [1],
        }
    )
    # protocol 5: the sessions are their own frame
    s.handle(
        {"type": "raceSessions", "channel": "race:9", "seq": 4, "ts": 1, "id": 9, "sessions": [{"id": 4}]}
    )
    assert s.single("race:9") == {
        "race": {"id": 9, "name": "GP"},
        "sessions": [{"id": 4}],
        "session": {"id": 4},
        "results": [1],
    }
    assert s.remove("race:9")
    assert s.single("race:9") is None


def test_state_games_frame_counts_its_seq_and_leaves_the_fixture() -> None:
    # esports games lists on fixture:{id} (since 2026-12-12): handed on, not merged into the fixture.
    s = StreamState(["fixture:5"])
    s.handle(snapshot("fixture:5", 1, fx(5)))
    games = [{"id": 1, "number": 1, "status": "finished", "home": {"score": 10, "periods": {"period1": 7}}}]
    assert (
        s.handle(
            {
                "type": "games",
                "channel": "fixture:5",
                "seq": 2,
                "ts": 1,
                "id": 5,
                "sport": "esports",
                "games": games,
            }
        )
        == []
    )
    assert s.handle(delta("fixture:5", 3, 5, {"homeScore": {"current": 1}})) == []  # no gap
    assert s.single("fixture:5") == {**fx(5), "homeScore": {**fx(5)["homeScore"], "current": 1}}


def test_state_skips_a_frame_type_it_does_not_know() -> None:
    # An additive frame type (e.g. pointByPoint for an older SDK): its seq counted, nothing merged, no error.
    s = StreamState(["fixture:5"])
    s.handle(snapshot("fixture:5", 1, fx(5)))
    unknown = {
        "type": "someFutureFrame",
        "channel": "fixture:5",
        "seq": 2,
        "ts": 1,
        "id": 5,
        "anything": {"nested": [1, 2]},
    }
    assert s.handle(unknown) == []
    assert s.handle(delta("fixture:5", 3, 5, {"homeScore": {"current": 1}})) == []  # no gap
    assert s.single("fixture:5") == {**fx(5), "homeScore": {**fx(5)["homeScore"], "current": 1}}


# --- against a local server ---


@respx.mock
def test_stream_snapshot_deltas_and_state(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        assert await c.recv() == {"type": "subscribe", "channel": "livescores"}
        await c.send(snapshot("livescores", 10, [fx(1), fx(2)]))
        await c.send(delta("livescores", 11, 2, {"status": {"type": "finished"}}))
        await c.send(delta("livescores", 12, 1, {"homeScore": {"current": 2}}))

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"])
        types = []
        for frame in stream:
            types.append(frame["type"])
            if len(types) == 4:
                break
        assert types == ["welcome", "snapshot", "delta", "delta"]
        assert list(stream.fixtures()) == [1]
        assert stream.fixtures()[1]["homeScore"]["current"] == 2
        assert stream.last_seq == {"livescores": 12}
        assert server.paths == ["/?ticket=t0"]


@respx.mock
def test_stream_resyncs_on_a_gap_and_reconnects_with_last_seq(client: SportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.send(snapshot("livescores", 10, [fx(1)]))
        await c.send(delta("livescores", 12, 1, {}))  # 11 lost
        assert await c.recv() == {"type": "resync", "channel": "livescores"}
        await c.send(snapshot("livescores", 13, [fx(1)]))
        await c.close(1011, "restart")

    async def second(c: Conn) -> None:
        await c.send(WELCOME)
        assert await c.recv() == {"type": "subscribe", "channel": "livescores", "lastSeq": 13}
        await c.send({"type": "subscribed", "channel": "livescores", "seq": 13, "ts": 1, "replayed": 0})

    with FakeServer([first, second]) as server:
        tickets = mock_tickets(server)
        stream = client.stream(["livescores"], initial_backoff=0.01)
        seen = []
        for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "subscribed":
                stream.close()
        assert seen == ["welcome", "snapshot", "delta", "snapshot", "welcome", "subscribed"]
        assert tickets.call_count == 2


@respx.mock
def test_an_ended_channel_hands_on_its_error_and_the_stream_goes_on(client: SportsAPI) -> None:
    message = "Premium odds ended on 27 December 2026."

    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.recv()
        await c.send({"type": "unsubscribed", "channel": "premiumOdds:live", "ts": 1})
        await c.send(
            {
                "type": "error",
                "code": "premium_odds_ended",
                "message": message,
                "channel": "premiumOdds:live",
                "ts": 1,
            }
        )
        await c.send(snapshot("livescores", 1, [fx(1)]))

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["premiumOdds:live", "livescores"])
        frames = []
        for frame in stream:
            frames.append(frame)
            if len(frames) == 4:
                break
        assert frames[2]["type"] == "error"
        assert frames[2]["code"] == "premium_odds_ended"
        assert frames[2]["message"] == message
        assert list(stream.fixtures()) == [1]
        assert server.connections == 1


@respx.mock
def test_policy_close_is_fatal(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        await c.close(1008, "api key revoked or account inactive")

    with FakeServer([conn]) as server:
        mock_tickets(server)
        with pytest.raises(StreamError) as info:
            list(client.stream(["livescores"], initial_backoff=0.01))
        assert info.value.close_code == 1008
        assert info.value.close_reason == "api key revoked or account inactive"
        assert server.connections == 1


def test_restart_close_reconnects_at_once(client: SportsAPI) -> None:
    stream = client.stream(["livescores"], initial_backoff=1.0)
    # 1012 after a welcome (failures 0): within RESTART_SPREAD, no backoff.
    assert stream._reconnect_delay(1012, 0) <= RESTART_SPREAD
    # 1012 again before a welcome: the backoff.
    assert stream._reconnect_delay(1012, 1) >= 1.4
    assert stream._reconnect_delay(1013, 0) >= 30.0
    assert 0.7 <= stream._reconnect_delay(1001, 0) <= 1.3


@respx.mock
def test_connection_cut_without_close_frame_reconnects_with_last_seq(client: SportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.send(snapshot("livescores", 42, [fx(1)]))
        await asyncio.sleep(0.05)
        c.cut()  # 1006: no close frame, as when a proxy or the network drops the connection

    async def second(c: Conn) -> None:
        await c.send(WELCOME)
        assert await c.recv() == {"type": "subscribe", "channel": "livescores", "lastSeq": 42}
        await c.send({"type": "subscribed", "channel": "livescores", "seq": 42, "ts": 1, "replayed": 0})

    with FakeServer([first, second]) as server:
        tickets = mock_tickets(server)
        errors: list[Exception] = []
        stream = client.stream(["livescores"], initial_backoff=0.01, on_error=errors.append)
        seen = []
        for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "subscribed":
                stream.close()
        assert seen == ["welcome", "snapshot", "welcome", "subscribed"]
        # A drop is a quiet reconnect: nothing reaches on_error (Cloudflare cuts, 2026-12-10).
        assert errors == []
        assert tickets.call_count == 2


@respx.mock
def test_invalid_ticket_close_reconnects(client: SportsAPI) -> None:
    async def refused(c: Conn) -> None:
        await c.close(1008, "invalid ticket")

    async def ok(c: Conn) -> None:
        await c.send(WELCOME)

    with FakeServer([refused, ok]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"], initial_backoff=0.01)
        first = next(iter(stream))
        assert first["type"] == "welcome"
        assert server.connections == 2
        stream.close()


@respx.mock
def test_other_protocol_version_is_an_error(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send({**WELCOME, "protocol": 6})

    with FakeServer([conn]) as server:
        mock_tickets(server)
        with pytest.raises(StreamError, match="protocol 6"):
            list(client.stream(["livescores"]))


@respx.mock
def test_ticket_refused_is_fatal(client: SportsAPI) -> None:
    respx.post(f"{BASE}/v2/stream/ticket").mock(
        return_value=httpx.Response(403, json={"error": {"code": "ws_not_available", "message": "no ws"}})
    )
    with pytest.raises(PermissionDeniedError):
        list(client.stream(["livescores"]))


@respx.mock
def test_subscribe_and_unsubscribe_while_open(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()  # livescores
        assert await c.recv() == {"type": "subscribe", "channel": "fixture:5"}
        await c.send(snapshot("fixture:5", 3, fx(5)))
        assert await c.recv() == {"type": "unsubscribe", "channel": "livescores"}
        await c.send({"type": "unsubscribed", "channel": "livescores", "ts": 1})

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"])
        for frame in stream:
            if frame["type"] == "welcome":
                stream.subscribe("fixture:5")
            elif frame["type"] == "snapshot":
                assert stream.fixture(5) == fx(5)
                stream.unsubscribe("livescores")
            elif frame["type"] == "unsubscribed":
                break
        assert stream.channels == ["fixture:5"]


@respx.mock
async def test_async_stream_reconnects_with_last_seq(aclient: AsyncSportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.send(snapshot("fixture:5", 7, fx(5)))
        await c.send(delta("fixture:5", 8, 5, {"homeScore": {"current": 1}}))
        await c.close(1001, "going away")

    async def second(c: Conn) -> None:
        await c.send(WELCOME)
        assert await c.recv() == {"type": "subscribe", "channel": "fixture:5", "lastSeq": 8}
        await c.send(delta("fixture:5", 9, 5, {"homeScore": {"current": 2}}))

    with FakeServer([first, second]) as server:
        mock_tickets(server)
        stream = aclient.stream(["fixture:5"], initial_backoff=0.01)
        seen = []
        async for frame in stream:
            seen.append(frame["type"])
            if len(seen) == 5:
                await stream.close()
        assert seen == ["welcome", "snapshot", "delta", "welcome", "delta"]
        held = stream.fixture(5)
        assert held is not None
        assert held["homeScore"]["current"] == 2
    await aclient.aclose()


@respx.mock
async def test_async_connection_cut_without_close_frame_reconnects(aclient: AsyncSportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.send(snapshot("fixture:5", 7, fx(5)))
        await asyncio.sleep(0.05)
        c.cut()

    async def second(c: Conn) -> None:
        await c.send(WELCOME)
        assert await c.recv() == {"type": "subscribe", "channel": "fixture:5", "lastSeq": 7}
        await c.send(delta("fixture:5", 8, 5, {"homeScore": {"current": 1}}))

    with FakeServer([first, second]) as server:
        mock_tickets(server)
        stream = aclient.stream(["fixture:5"], initial_backoff=0.01)
        seen = []
        async for frame in stream:
            seen.append(frame["type"])
            if len(seen) == 4:
                await stream.close()
        assert seen == ["welcome", "snapshot", "welcome", "delta"]
    await aclient.aclose()


# --- a connection that dies without a close (2026-11-14) ---

FAST = {**WELCOME, "heartbeatMs": 100}
"""A welcome whose heartbeat makes a silent connection dead after 0.25 s."""


def test_silent_connection_reconnects_at_once(client: SportsAPI) -> None:
    stream = client.stream(["livescores"], initial_backoff=1.0)
    assert stream._reconnect_delay(None, 0, silent=True) == 0.0
    # Silent again before a welcome: the backoff.
    assert stream._reconnect_delay(None, 1, silent=True) >= 1.4


@respx.mock
def test_stream_drops_a_silent_connection_and_says_reconnected(client: SportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(FAST)
        await c.recv()
        await c.send(snapshot("fixture:5", 7, fx(5)))
        # Then nothing: no ping, no close — the network went away under the socket.

    async def second(c: Conn) -> None:
        await c.send(FAST)
        assert await c.recv() == {"type": "subscribe", "channel": "fixture:5", "lastSeq": 7}
        await c.send(delta("fixture:5", 8, 5, {"homeScore": {"current": 1}}))

    downs: list[float] = []
    with FakeServer([first, second]) as server:
        route = mock_tickets(server)
        stream = client.stream(["fixture:5"], initial_backoff=5.0, on_reconnected=downs.append)
        seen = []
        for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "delta":
                stream.close()
        assert seen == ["welcome", "snapshot", "welcome", "delta"]
        assert route.call_count == 2
        assert len(downs) == 1
        assert 0 <= downs[0] < 1
        held = stream.fixture(5)
        assert held is not None
        assert held["homeScore"]["current"] == 1


@respx.mock
def test_stream_keeps_a_connection_the_server_pings(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        for_ping = {"type": "ping", "ts": 1}
        await c.send(FAST)
        await c.recv()
        for _ in range(8):
            await asyncio.sleep(0.06)
            await c.send(for_ping)
        await c.send(snapshot("livescores", 1, []))

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"])
        for frame in stream:
            if frame["type"] == "snapshot":
                stream.close()
        assert server.connections == 1


@respx.mock
async def test_async_stream_drops_a_silent_connection(aclient: AsyncSportsAPI) -> None:
    async def first(c: Conn) -> None:
        await c.send(FAST)
        await c.recv()
        await c.send(snapshot("fixture:5", 7, fx(5)))

    async def second(c: Conn) -> None:
        await c.send(FAST)
        assert await c.recv() == {"type": "subscribe", "channel": "fixture:5", "lastSeq": 7}
        await c.send(delta("fixture:5", 8, 5, {"homeScore": {"current": 3}}))

    downs: list[float] = []
    with FakeServer([first, second]) as server:
        mock_tickets(server)
        stream = aclient.stream(["fixture:5"], initial_backoff=5.0, on_reconnected=downs.append)
        seen = []
        async for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "delta":
                await stream.close()
        assert seen == ["welcome", "snapshot", "welcome", "delta"]
        assert len(downs) == 1
    await aclient.aclose()


@respx.mock
@pytest.mark.parametrize(
    ("status", "code"), [(401, "unauthorized"), (402, "free_trial_ended"), (403, "ws_not_available")]
)
async def test_async_ticket_refused_is_fatal(aclient: AsyncSportsAPI, status: int, code: str) -> None:
    route = respx.post(f"{BASE}/v2/stream/ticket").mock(
        return_value=httpx.Response(status, json={"error": {"code": code, "message": code}})
    )
    with pytest.raises(SportsAPIError) as info:
        async for _ in aclient.stream(["livescores"]):
            pass
    assert info.value.status == status
    assert route.call_count == 1
    await aclient.aclose()


@respx.mock
async def test_async_other_protocol_version_is_an_error(aclient: AsyncSportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send({**WELCOME, "protocol": 4})

    with FakeServer([conn]) as server:
        mock_tickets(server)
        with pytest.raises(StreamError, match="protocol 4"):
            async for _ in aclient.stream(["livescores"]):
                pass
    await aclient.aclose()


@respx.mock
def test_connect_options_reach_the_socket(client: SportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"], connect_options={"source_address": ("127.0.0.1", 0)})
        assert next(iter(stream))["type"] == "welcome"
        stream.close()
    with pytest.raises(TypeError):
        # an option the socket does not know is not swallowed
        next(iter(client.stream(["livescores"], connect_options={"no_such_option": 1})))


@respx.mock
async def test_async_connect_options_reach_the_socket(aclient: AsyncSportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = aclient.stream(["livescores"], connect_options={"local_addr": ("127.0.0.1", 0)})
        async for frame in stream:
            assert frame["type"] == "welcome"
            await stream.close()
    await aclient.aclose()


@respx.mock
def test_ticket_quota_exceeded_is_fatal(client: SportsAPI) -> None:
    route = respx.post(f"{BASE}/v2/stream/ticket").mock(
        return_value=httpx.Response(429, json={"error": {"code": "quota_exceeded", "message": "used up"}})
    )
    with pytest.raises(RateLimitError):
        list(client.stream(["livescores"]))
    assert route.call_count == 1


@respx.mock
def test_transient_ticket_failure_reaches_on_error_and_reconnects(client: SportsAPI) -> None:
    async def ok(c: Conn) -> None:
        await c.send(WELCOME)

    with FakeServer([ok]) as server:
        counter = itertools.count()

        def answer(_: httpx.Request) -> httpx.Response:
            if next(counter) == 0:
                return httpx.Response(500, json={"error": {"code": "internal_error", "message": "oops"}})
            return httpx.Response(200, json={"data": {"ticket": "t0", "url": server.url(0)}})

        respx.post(f"{BASE}/v2/stream/ticket").mock(side_effect=answer)
        errors: list[Exception] = []
        stream = client.stream(["livescores"], initial_backoff=0.01, on_error=errors.append)
        assert next(iter(stream))["type"] == "welcome"
        stream.close()
        assert len(errors) == 1
        assert isinstance(errors[0], SportsAPIError)
        assert errors[0].status == 500


@respx.mock
def test_a_frame_that_is_not_json_is_skipped(client: SportsAPI, caplog: pytest.LogCaptureFixture) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.ws.send("not json {")
        await c.send(snapshot("livescores", 1, [fx(1)]))

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = client.stream(["livescores"])
        seen = []
        for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "snapshot":
                break
        assert seen == ["welcome", "snapshot"]
        assert "not JSON" in caplog.text


@respx.mock
async def test_async_a_frame_that_is_not_json_is_skipped(aclient: AsyncSportsAPI) -> None:
    async def conn(c: Conn) -> None:
        await c.send(WELCOME)
        await c.recv()
        await c.ws.send("\x00")
        await c.send(snapshot("livescores", 1, [fx(1)]))

    with FakeServer([conn]) as server:
        mock_tickets(server)
        stream = aclient.stream(["livescores"])
        seen = []
        async for frame in stream:
            seen.append(frame["type"])
            if frame["type"] == "snapshot":
                await stream.close()
        assert seen == ["welcome", "snapshot"]
    await aclient.aclose()
