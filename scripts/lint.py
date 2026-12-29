#!/usr/bin/env python3
"""Client-side cached `soldr lint python --check` entrypoint for forge-ci/forge.

Uses `zccache fp` two-layer fingerprinting (`.cache/soldr-lint-fp.json`) so
unchanged trees skip in < 1s while warm lint runs stay well under 120s.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _env  # noqa: E402
from _env import EnvKey  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT / ".cache" / "soldr-lint-fp.json"
FP_EXTENSIONS = ("py", "pyi", "toml", "json")
FP_EXCLUDES = (".cache", ".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache")


def _fp_check(zccache: str) -> int:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    cmd = [zccache, "fp", "--cache-file", str(CACHE_FILE), "check", "--root", str(ROOT)]
    for ext in FP_EXTENSIONS:
        cmd.extend(["--ext", ext])
    for exc in FP_EXCLUDES:
        cmd.extend(["--exclude", exc])
    return subprocess.run(cmd, cwd=ROOT, timeout=30, check=False).returncode


def _fp_mark(zccache: str, ok: bool) -> None:
    verb = "mark-success" if ok else "mark-failure"
    subprocess.run([zccache, "fp", "--cache-file", str(CACHE_FILE), verb], cwd=ROOT, timeout=30, check=False)


PYRIGHTER_WHEEL = "https://github.com/forge-ci/pyrighter/releases/download/v0.4.0/pyrighter-0.4.0-py3-none-any.whl"


def main(argv: list[str]) -> int:
    use_cache = "--no-cache" not in argv and not _env.flag(EnvKey.CI)
    zccache = shutil.which("zccache") if use_cache else None
    if zccache is not None:
        fp_rc = _fp_check(zccache)
        if fp_rc == 1:
            print("soldr lint python --check: cache hit (zccache fp unchanged)", flush=True)
            return 0
        if fp_rc != 0:
            zccache = None

    cmd = [
        "soldr",
        "lint",
        "python",
        "--check",
        "--only",
        "python: ruff format",
        "--only",
        "python: ruff check",
    ]
    print(f"$ {shlex.join(cmd)}", flush=True)
    rc = subprocess.run(cmd, cwd=ROOT, timeout=120, check=False).returncode
    if rc == 0:
        pyrighter_cmd = [
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "--with",
            PYRIGHTER_WHEEL,
            "--with",
            "pyyaml",
            "--with",
            "pytest",
            "pyrighter",
            "--baselinemode",
            "lock",
            "--threads",
        ]
        print(f"$ {shlex.join(pyrighter_cmd)}", flush=True)
        rc = subprocess.run(pyrighter_cmd, cwd=ROOT, timeout=120, check=False).returncode
    if zccache is not None:
        _fp_mark(zccache, rc == 0)
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
