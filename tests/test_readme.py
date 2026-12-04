"""The README's examples compile and name only methods and errors the SDK has."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import sportsapi
from sportsapi import SportsAPI

README = (Path(__file__).resolve().parent.parent / "README.md").read_text()
BLOCKS = re.findall(r"```python\n(.*?)```", README, re.S)


def test_readme_has_examples() -> None:
    assert len(BLOCKS) >= 4


@pytest.mark.parametrize("block", BLOCKS)
def test_readme_block_compiles(block: str) -> None:
    compile(block, "README.md", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)


def test_readme_methods_exist() -> None:
    client = SportsAPI(api_key="k")
    calls = set(re.findall(r"\ba?client\.([a-z_]+)\.([a-z_]+)\(", README))
    assert calls
    for tag, method in calls:
        assert callable(getattr(getattr(client, tag), method, None)), f"{tag}.{method}"


def test_readme_imports_exist() -> None:
    for block in BLOCKS:
        for node in ast.walk(
            compile(block, "README.md", "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        ):
            if isinstance(node, ast.ImportFrom) and node.module == "sportsapi":
                for alias in node.names:
                    assert hasattr(sportsapi, alias.name), alias.name
