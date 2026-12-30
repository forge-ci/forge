#!/usr/bin/env python3
"""Reuse only successful Soldr Ruff checks within the current job."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import _env
from _env import EnvKey

ROOT = Path(__file__).resolve().parent.parent
SOLDR = ["soldr", "lint", "python", "--check", "--only", "python: ruff format", "--only", "python: ruff check"]
PYRIGHTER_WHEEL = "https://github.com/forge-ci/pyrighter/releases/download/v0.4.0/pyrighter-0.4.0-py3-none-any.whl"


def _marker() -> Path | None:
    # Actions cleans RUNNER_TEMP between jobs. Never restore a result from
    # the source tree, the dependency cache, or a shared CI home directory.
    runner = _env.get_str(EnvKey.RUNNER_TEMP)
    if runner:
        base = Path(runner)
    elif _env.flag(EnvKey.CI):
        return None
    else:
        base = Path.home() / ".cache"
    if not base.is_absolute():
        return None
    directory = base / "forge-lint"
    if directory.resolve().is_relative_to(ROOT) or directory.is_symlink():
        return None
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = directory / hashlib.sha256(os.fsencode(ROOT)).hexdigest()
    return None if marker.is_symlink() else marker


def _raise_walk_error(error: OSError) -> None:
    raise error


def parse_custom_discovery(path: Path) -> bool:
    # Custom includes can select arbitrary extensions, exclude can re-enable
    # generated trees, and extend or src can refer outside the checkout.
    try:
        with path.open("rb") as stream:
            config = tomllib.load(stream)
        if path.name == "pyproject.toml":
            config = config.get("tool", {}).get("ruff", {})
        return bool({"include", "extend-include", "exclude", "extend", "src"} & config.keys())
    except (ValueError, AttributeError):
        return True


def _fingerprint() -> str | None:
    # Soldr pins Ruff and invokes it via uv. Include the actual executables
    # so even in-place upgrades with unchanged version strings invalidate.
    digest = hashlib.sha256()
    digest.update(json.dumps(SOLDR).encode())
    for name in ("soldr", "uv"):
        executable = shutil.which(name)
        if not executable:
            return None
        with Path(executable).open("rb") as stream:
            digest.update(os.fsencode(executable) + b"\0" + hashlib.file_digest(stream, "sha256").digest())

    # Ruff walks untracked files too. Hash contents, including nested config,
    # ignore rules, notebooks and stubs, even on same-size/mtime rewrites.
    for directory, dirs, files in os.walk(ROOT, onerror=_raise_walk_error):
        root = Path(directory)
        # I001 uses directory existence under the project and src roots to
        # classify first-party imports, even for empty or ignored directories.
        dirs.sort()
        for name in dirs:
            path = root / name
            if path.is_symlink():
                return None
            digest.update(b"D" + os.fsencode(path.relative_to(ROOT)) + b"\0")
        dirs[:] = [
            name for name in dirs if name not in {".git", "__pycache__", ".ruff_cache", ".pytest_cache", ".venv"}
        ]
        for name in sorted(files):
            path = root / name
            if path.is_symlink():
                return None
            if name in {"pyproject.toml", "ruff.toml", ".ruff.toml"} and parse_custom_discovery(path):
                return None
            if path.suffix.lower() in {".py", ".pyi", ".ipynb", ".toml", ".json", ".lock"} or name in {
                ".gitignore",
                ".ignore",
                ".git",
            }:
                digest.update(b"F" + os.fsencode(path.relative_to(ROOT)) + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    exclude = ROOT / ".git/info/exclude"
    if exclude.is_file():
        digest.update(exclude.read_bytes())
    return digest.hexdigest()


def _run(cmd: list[str]) -> int:
    print(f"$ {shlex.join(cmd)}", flush=True)
    # Never accept Ruff's mtime-based state from the checkout on a miss.
    env = _env.child_env({EnvKey.RUFF_NO_CACHE: "true"})
    return subprocess.run(cmd, cwd=ROOT, env=env, timeout=120, check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    try:
        marker = None if args.no_cache else _marker()
        key = _fingerprint() if marker else None
        hit = bool(marker and key and marker.is_file() and marker.read_bytes() == key.encode())
    except OSError:
        marker = key = None
        hit = False
    if hit:
        print("soldr lint python --check: cache hit", flush=True)
    else:
        rc = _run(SOLDR)
        if rc:
            return rc

    # Type checking uses a dynamically resolved environment. Always run it.
    rc = _run(
        [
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
    )
    if not hit and not rc and marker and key:
        try:
            if key == _fingerprint():
                with tempfile.NamedTemporaryFile(dir=marker.parent, delete=False) as stream:
                    stream.write(key.encode())
                os.replace(stream.name, marker)
        except OSError:
            pass  # Unavailable cache storage cannot change the lint result.
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
