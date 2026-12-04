from __future__ import annotations

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

import sportsapi
from sportsapi import AsyncSportsAPI, SportsAPI
from sportsapi._generated.operations import OPERATIONS

ROOT = Path(__file__).resolve().parent.parent
SPEC = json.loads((ROOT / "openapi.json").read_text())


def snake(s: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", s).lower()


def spec_operations() -> list[str]:
    ids = [op["operationId"] for methods in SPEC["paths"].values() for op in methods.values()]
    return [i for i in ids if not i.startswith("stream.")]  # the stream core mints tickets


def test_one_method_per_operation_sync_and_async() -> None:
    assert sorted(o[0] for o in OPERATIONS) == sorted(spec_operations())
    sync, aio = SportsAPI(api_key="k"), AsyncSportsAPI(api_key="k")
    for op_id in spec_operations():
        tag, action = op_id.split(".")
        method = getattr(getattr(sync, snake(tag)), snake(action))
        amethod = getattr(getattr(aio, snake(tag)), snake(action))
        assert callable(method), op_id
        assert inspect.iscoroutinefunction(amethod), op_id
    assert not hasattr(sync, "stream_")
    assert callable(sync.stream)


def test_paged_operations_have_pages_iterators() -> None:
    client = SportsAPI(api_key="k")
    paged = []
    for methods in SPEC["paths"].values():
        for op in methods.values():
            names = {p["name"] for p in op.get("parameters", []) if p["in"] == "query"}
            env = next(v for k, v in op["responses"].items() if k.startswith("2"))["content"][
                "application/json"
            ]["schema"]
            if "page" in names and "hasNextPage" in env["properties"].get("meta", {}).get("properties", {}):
                tag, action = op["operationId"].split(".")
                assert callable(getattr(getattr(client, snake(tag)), f"{snake(action)}_pages")), op[
                    "operationId"
                ]
                paged.append(op["operationId"])
    assert "teams.fixtures" in paged
    assert "leagues.playerStatistics" in paged


def test_generated_code_is_current() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "codegen" / "generate.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + " (run `uv run python codegen/generate.py`)"


def test_version_matches_pyproject() -> None:
    found = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert found is not None
    assert found.group(1) == sportsapi.__version__


def test_ws_frame_union_covers_every_frame() -> None:
    frames = {n for n, s in SPEC["components"]["schemas"].items() if n.startswith("Ws") and "properties" in s}
    alias = sportsapi.types.WsFrame
    assert isinstance(alias, str)
    assert set(alias.split(" | ")) == {
        n for n in frames if "const" in SPEC["components"]["schemas"][n]["properties"]["type"]
    }
