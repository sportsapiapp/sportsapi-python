"""How a WebSocket ``delta``'s ``changes`` (a partial Fixture) is merged into a held fixture."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

__all__ = ["merge_odds", "merge_patch", "merge_tracking"]

MAP_KEYS = frozenset({"periods", "tieBreaks", "innings"})
"""Maps in which ``null`` means "removed upstream": the key is deleted."""


def merge_patch(target: dict[str, Any], patch: Mapping[str, Any], *, _in_map: bool = False) -> dict[str, Any]:
    """Merge ``patch`` into ``target`` in place and return ``target``.

    Plain objects merge key by key, recursively; lists and scalars replace; ``null`` inside a
    ``periods``, ``tieBreaks`` or ``innings`` map deletes that key, ``null`` anywhere else sets it to None
    (``clock: null`` = the match finished).
    """
    for key, value in patch.items():
        if value is None:
            if _in_map:
                target.pop(key, None)
            else:
                target[key] = None
        elif isinstance(value, Mapping):
            held = target.get(key)
            if not isinstance(held, dict):
                held = {}
                target[key] = held
            merge_patch(held, value, _in_map=key in MAP_KEYS)
        else:
            target[key] = copy.deepcopy(value)
    return target


def merge_odds(held: dict[str, Any], frame: Mapping[str, Any]) -> dict[str, Any]:
    """Apply an ``odds`` frame (channel ``odds:{id}``) to the held Odds in place and return it.

    A market in ``frame["markets"]`` replaces the held market with the same ``key`` (in place) or is
    appended; a key in ``frame["removed"]`` is deleted; ``updatedAt`` becomes the frame's,
    and ``stale`` / ``staleSince`` when the frame carries them.
    """
    incoming: dict[str, Any] = {}
    for m in frame.get("markets") or []:
        if isinstance(m, Mapping) and isinstance(m.get("key"), str):
            incoming[m["key"]] = copy.deepcopy(dict(m))
    gone = {k for k in frame.get("removed") or [] if isinstance(k, str)}
    markets: list[Any] = []
    for m in held.get("markets") or []:
        key = m.get("key") if isinstance(m, Mapping) else None
        if key in gone:
            continue
        markets.append(incoming.pop(key) if isinstance(key, str) and key in incoming else m)
    markets.extend(incoming.values())
    held["markets"] = markets
    held["updatedAt"] = frame.get("updatedAt", held.get("updatedAt"))
    if "stale" in frame:
        held["stale"] = frame["stale"]
        held["staleSince"] = frame.get("staleSince")
    return held


def _upsert_by_key(items: list[Any], item: Mapping[str, Any]) -> None:
    """Replace the entry of ``items`` with ``item``'s ``key`` (in place), or append a copy."""
    copied = copy.deepcopy(dict(item))
    for i, e in enumerate(items):
        if isinstance(e, Mapping) and e.get("key") == copied.get("key"):
            items[i] = copied
            return
    items.append(copied)


def merge_tracking(held: dict[str, Any], frame: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a ``tracking:{id}`` frame to the held TrackingSnapshot in place and return it.

    ``ball`` appends its ``frame`` to ``ball``; ``trackedEvent`` replaces the held event with the
    same ``key`` (in place) or is appended; ``timelineEvent`` (since 2026-11-13) does the same in
    ``timeline`` for ``op`` "upsert" and deletes the event with that ``key`` for ``op`` "remove";
    ``trackingStatus`` sets ``tracking.final`` / ``tracking.complete`` (nothing
    while ``tracking`` is None); ``scoutSpots`` (since 2026-12-12, ice hockey) replaces ``spots``;
    ``rallyEvent`` (since 2026-12-12, table tennis) upserts or deletes by ``key`` in ``rally`` like
    ``timelineEvent``. Other frames change nothing.
    """
    kind = frame.get("type")
    if kind == "ball" and isinstance(frame.get("frame"), Mapping):
        held.setdefault("ball", []).append(copy.deepcopy(dict(frame["frame"])))
    elif kind == "trackedEvent" and isinstance(frame.get("event"), Mapping):
        _upsert_by_key(held.setdefault("events", []), frame["event"])
    elif kind == "timelineEvent":
        # A snapshot from a server before 2026-11-13 has no timeline: start one.
        timeline: list[Any] = held.setdefault("timeline", [])
        if frame.get("op") == "remove":
            key = frame.get("key")
            timeline[:] = [e for e in timeline if not (isinstance(e, Mapping) and e.get("key") == key)]
        elif isinstance(frame.get("event"), Mapping):
            _upsert_by_key(timeline, frame["event"])
    elif kind == "rallyEvent":
        rally: list[Any] = held.setdefault("rally", [])
        if frame.get("op") == "remove":
            key = frame.get("key")
            rally[:] = [e for e in rally if not (isinstance(e, Mapping) and e.get("key") == key)]
        elif isinstance(frame.get("event"), Mapping):
            _upsert_by_key(rally, frame["event"])
    elif kind == "scoutSpots" and isinstance(frame.get("spots"), Mapping):
        held["spots"] = copy.deepcopy(dict(frame["spots"]))
    elif kind == "trackingStatus":
        summary = held.get("tracking")
        if isinstance(summary, dict):
            summary["final"] = frame.get("final", summary.get("final"))
            summary["complete"] = frame.get("complete", summary.get("complete"))
    return held
