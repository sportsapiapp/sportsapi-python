from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent


def load_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sportsapi_codegen", ROOT / "codegen" / "generate.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_meta_key_that_is_a_python_keyword_uses_the_functional_form() -> None:
    """A meta key such as ``from`` (2026-11-24: a tz bound once named so) must not break the module."""
    gen = load_generator()
    openapi = json.loads((ROOT / "openapi.json").read_text())
    ok = openapi["paths"]["/v2/fixtures"]["get"]["responses"]["200"]
    meta = ok["content"]["application/json"]["schema"]["properties"]["meta"]
    meta["properties"]["from"] = {"type": "string"}
    types_src = gen.generate(openapi)["types.py"]
    ast.parse(types_src)
    assert 'FixturesListMeta = TypedDict(\n    "FixturesListMeta",' in types_src
    assert '"from": "str",' in types_src
