"""Guardrails for typed environment access and docs/env.json parity."""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _env  # noqa: E402
from _env import EnvKey  # noqa: E402

_RAW_ENV_ATTRS = frozenset({"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv"})


def test_no_raw_os_env_calls_outside_env_adapter() -> None:
    offenders: list[str] = []
    for path in sorted((ROOT / "scripts").glob("*.py")):
        if path.name == "_env.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in _RAW_ENV_ATTRS
            ):
                offenders.append(f"{path.name}:{node.lineno}: os.{node.attr}")
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in _RAW_ENV_ATTRS:
                        offenders.append(f"{path.name}:{node.lineno}: from os import {alias.name}")
    assert not offenders, f"raw env access outside scripts/_env.py: {offenders}"


def test_docs_env_json_matches_env_key_enum() -> None:
    catalog = json.loads((ROOT / "docs" / "env.json").read_text(encoding="utf-8"))
    assert isinstance(catalog, list)
    json_names = {entry["name"] for entry in catalog}
    enum_names = {key.value for key in EnvKey}
    assert json_names == enum_names


def test_parse_bool_canonical_values() -> None:
    for truthy in ("1", "true", "TRUE", "yes", "on", " True "):
        assert _env.parse_bool(truthy) is True
    for falsy in ("0", "false", "FALSE", "no", "off", "", None, "invalid"):
        assert _env.parse_bool(falsy) is False
    assert _env.parse_bool(None, default=True) is True
    assert _env.parse_bool("", default=True) is True
