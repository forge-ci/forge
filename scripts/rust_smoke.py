#!/usr/bin/env python3
"""Native smoke arguments for a Forge-built Rust binary.

Most tools answer ``--version``. Some do not: cargo-binstall's ``--version``
is its version-requirement option and needs a value, so it is smoked with
``-V``. Per-tool overrides live in ``rust-tools.json`` as ``smoke_args``.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

DEFAULT_SMOKE_ARGS = ("--version",)
MANAGED_PATH = Path(__file__).resolve().parents[1] / "rust-tools.json"


class _ManagedField(Enum):
    TOOLS = "tools"
    VERSION = "version"
    BINARY = "binary"
    SOURCE = "source"
    SOURCE_REF = "source_ref"
    SMOKE_ARGS = "smoke_args"


@dataclass(frozen=True)
class ManagedTool:
    name: str
    version: str | None
    binary: str | None
    source: str | None
    source_ref: str | None
    smoke_args: tuple[str, ...]


def load_managed_tools(managed_path: Path = MANAGED_PATH) -> dict[str, ManagedTool]:
    raw: object = json.loads(managed_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise SystemExit(f"Invalid managed tools manifest: {managed_path}")
    raw_tools = raw.get(_ManagedField.TOOLS.value)
    if not isinstance(raw_tools, Mapping):
        raise SystemExit(f"Invalid managed tools table: {managed_path}")
    result: dict[str, ManagedTool] = {}
    for tool_name, entry in raw_tools.items():
        if not isinstance(tool_name, str) or not isinstance(entry, Mapping):
            continue
        raw_smoke = entry.get(_ManagedField.SMOKE_ARGS.value)
        if raw_smoke is None:
            parsed_smoke = DEFAULT_SMOKE_ARGS
        elif isinstance(raw_smoke, list) and raw_smoke and all(isinstance(item, str) and item for item in raw_smoke):
            parsed_smoke = tuple(raw_smoke)
        else:
            raise SystemExit(f"{tool_name} smoke_args must be a non-empty list of strings")

        def _opt_str(field: _ManagedField) -> str | None:
            val = entry.get(field.value)
            return val if isinstance(val, str) else None

        result[tool_name] = ManagedTool(
            name=tool_name,
            version=_opt_str(_ManagedField.VERSION),
            binary=_opt_str(_ManagedField.BINARY),
            source=_opt_str(_ManagedField.SOURCE),
            source_ref=_opt_str(_ManagedField.SOURCE_REF),
            smoke_args=parsed_smoke,
        )
    return result


def smoke_args(tool: str, managed_path: Path = MANAGED_PATH) -> list[str]:
    tools = load_managed_tools(managed_path)
    managed = tools.get(tool)
    if managed is None:
        return list(DEFAULT_SMOKE_ARGS)
    return list(managed.smoke_args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool", required=True)
    args = parser.parse_args()
    print(" ".join(smoke_args(args.tool)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
