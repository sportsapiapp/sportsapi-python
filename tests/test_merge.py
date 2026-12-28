from __future__ import annotations

from typing import Any

from sportsapi import merge_odds, merge_patch, merge_tracking


def test_nested_objects_merge_key_by_key() -> None:
    held: dict[str, Any] = {
        "homeScore": {"current": 0, "periods": {"period1": 0}},
        "status": {"type": "inprogress"},
    }
    merge_patch(held, {"homeScore": {"current": 1, "periods": {"period2": 1}}})
    assert held["homeScore"] == {"current": 1, "periods": {"period1": 0, "period2": 1}}
    assert held["status"] == {"type": "inprogress"}


def test_null_in_periods_and_tie_breaks_deletes() -> None:
    held: dict[str, Any] = {
        "awayScore": {"periods": {"period1": 3, "period2": 1}, "tieBreaks": {"period1": 7}}
    }
    merge_patch(held, {"awayScore": {"periods": {"period2": None}, "tieBreaks": {"period1": None}}})
    assert held["awayScore"] == {"periods": {"period1": 3}, "tieBreaks": {}}


def test_null_in_innings_deletes_when_the_sides_change() -> None:
    held: dict[str, Any] = {"home": {"id": 1}, "homeScore": {"innings": {"inning1": {"runs": 9}}}}
    merge_patch(held, {"home": {"id": 2}, "homeScore": {"innings": {"inning1": None}}})
    assert held == {"home": {"id": 2}, "homeScore": {"innings": {}}}


def test_null_elsewhere_sets_null() -> None:
    held: dict[str, Any] = {"clock": {"periodStartedAt": "x"}, "winner": None}
    merge_patch(held, {"clock": None, "winner": "away"})
    assert held == {"clock": None, "winner": "away"}


def test_lists_replace_and_new_maps_drop_nulls() -> None:
    held: dict[str, Any] = {"tags": [1, 2]}
    patch: dict[str, Any] = {"tags": [3], "homeScore": {"periods": {"period1": 1, "period2": None}}}
    merge_patch(held, patch)
    assert held == {"tags": [3], "homeScore": {"periods": {"period1": 1}}}
    patch["tags"].append(4)
    assert held["tags"] == [3]  # copied, not shared


def test_merge_odds_takes_the_stale_mark() -> None:
    held = {"updatedAt": "t0", "markets": [{"key": "a"}], "stale": False, "staleSince": None}
    empty = {"updatedAt": "t0", "markets": [], "removed": []}
    merge_odds(held, {**empty, "stale": True, "staleSince": "t0"})
    assert held == {"updatedAt": "t0", "markets": [{"key": "a"}], "stale": True, "staleSince": "t0"}
    merge_odds(held, empty)
    assert held["stale"] is True
    merge_odds(held, {**empty, "stale": False, "staleSince": None})
    assert (held["stale"], held["staleSince"]) == (False, None)


def test_merge_odds_by_market_key() -> None:
    held: dict[str, Any] = {
        "fixtureId": 1,
        "updatedAt": "t0",
        "markets": [{"key": "a", "v": 1}, {"key": "b", "v": 1}, {"key": "c", "v": 1}],
    }
    merge_odds(
        held, {"updatedAt": "t1", "markets": [{"key": "b", "v": 2}, {"key": "d", "v": 1}], "removed": ["a"]}
    )
    assert held == {
        "fixtureId": 1,
        "updatedAt": "t1",
        "markets": [{"key": "b", "v": 2}, {"key": "c", "v": 1}, {"key": "d", "v": 1}],
    }


def test_merge_tracking_appends_ball_adds_events_by_key_and_applies_status() -> None:
    held: dict[str, Any] = {
        "fixtureId": 1,
        "tracking": {"fixtureId": 1, "final": False, "complete": False},
        "ball": [{"at": "t0", "x": 1, "y": 1}],
        "events": [{"key": "a", "type": "pass"}, {"key": "b", "type": "shot"}],
    }
    merge_tracking(held, {"type": "ball", "frame": {"at": "t1", "x": 2, "y": 2}})
    merge_tracking(held, {"type": "trackedEvent", "event": {"key": "a", "type": "goal"}})
    merge_tracking(held, {"type": "trackedEvent", "event": {"key": "c", "type": "corner"}})
    merge_tracking(held, {"type": "trackingStatus", "final": True, "complete": True})
    assert held == {
        "fixtureId": 1,
        "tracking": {"fixtureId": 1, "final": True, "complete": True},
        "ball": [{"at": "t0", "x": 1, "y": 1}, {"at": "t1", "x": 2, "y": 2}],
        "events": [
            {"key": "a", "type": "goal"},
            {"key": "b", "type": "shot"},
            {"key": "c", "type": "corner"},
        ],
    }
    empty: dict[str, Any] = {"fixtureId": 1, "tracking": None, "ball": [], "events": []}
    merge_tracking(empty, {"type": "trackingStatus", "final": True, "complete": False})
    assert empty["tracking"] is None


def test_merge_tracking_scout_spots_replace_the_held_set() -> None:
    held: dict[str, Any] = {"fixtureId": 1, "tracking": None, "ball": [], "events": [], "spots": None}
    spots = {"at": "2026-12-11T11:46:26.000Z", "spots": [{"x": 85, "y": 27, "side": "away"}]}
    merge_tracking(held, {"type": "scoutSpots", "spots": spots})
    assert held["spots"] == spots


def test_merge_tracking_rally_upserts_and_removes_by_key() -> None:
    held: dict[str, Any] = {"fixtureId": 1, "tracking": None, "ball": [], "events": []}
    bounce = {"key": "r1", "at": "2026-12-11T13:57:22.042Z", "type": "bounce"}
    merge_tracking(held, {"type": "rallyEvent", "op": "upsert", "key": "r1", "event": bounce})
    assert held["rally"] == [bounce]
    net = {**bounce, "type": "net"}
    merge_tracking(held, {"type": "rallyEvent", "op": "upsert", "key": "r1", "event": net})
    assert held["rally"] == [{**bounce, "type": "net"}]
    merge_tracking(held, {"type": "rallyEvent", "op": "remove", "key": "r1", "event": None})
    assert held["rally"] == []


def test_merge_tracking_timeline_upserts_and_removes_by_key() -> None:
    held: dict[str, Any] = {
        "tracking": None,
        "ball": [],
        "events": [],
        "timeline": [{"key": "t1", "type": "dartThrow"}, {"key": "t2", "type": "visit"}],
    }
    merge_tracking(
        held,
        {"type": "timelineEvent", "op": "upsert", "key": "t1", "event": {"key": "t1", "type": "checkout"}},
    )
    merge_tracking(
        held, {"type": "timelineEvent", "op": "upsert", "key": "t3", "event": {"key": "t3", "type": "legWon"}}
    )
    merge_tracking(held, {"type": "timelineEvent", "op": "remove", "key": "t2", "event": None})
    assert held["timeline"] == [{"key": "t1", "type": "checkout"}, {"key": "t3", "type": "legWon"}]
    old: dict[str, Any] = {"tracking": None, "ball": [], "events": []}
    merge_tracking(
        old, {"type": "timelineEvent", "op": "upsert", "key": "x", "event": {"key": "x", "type": "goal"}}
    )
    assert old["timeline"] == [{"key": "x", "type": "goal"}]
