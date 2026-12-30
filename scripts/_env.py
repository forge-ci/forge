"""Typed environment variable access for forge scripts.

This module is the single authorized boundary for ``os.environ`` reads and
child-process environment construction in ``scripts/``. All keys are
enumerated in ``EnvKey`` and mirrored in ``docs/env.json``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import Enum

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


class EnvKey(Enum):
    CI = "CI"
    CONAN_HOME = "CONAN_HOME"
    CONAN_OPTIONS = "CONAN_OPTIONS"
    FORGE_BUILD_TYPE = "FORGE_BUILD_TYPE"
    FORGE_CONAN_ARCH = "FORGE_CONAN_ARCH"
    FORGE_CONAN_OPTIONS = "FORGE_CONAN_OPTIONS"
    FORGE_CONAN_OS = "FORGE_CONAN_OS"
    FORGE_HOST_TRIPLET = "FORGE_HOST_TRIPLET"
    FORGE_IN_CONTAINER = "FORGE_IN_CONTAINER"
    FORGE_LIBC = "FORGE_LIBC"
    FORGE_MINGW = "FORGE_MINGW"
    FORGE_NAME = "FORGE_NAME"
    FORGE_RECIPE_PATH = "FORGE_RECIPE_PATH"
    FORGE_VERSION = "FORGE_VERSION"
    GITHUB_ENV = "GITHUB_ENV"
    GITHUB_OUTPUT = "GITHUB_OUTPUT"
    GITHUB_PATH = "GITHUB_PATH"
    GLIBC_FLOOR = "GLIBC_FLOOR"
    LINUX_ARM64 = "LINUX_ARM64"
    LINUX_ARM64_MUSL = "LINUX_ARM64_MUSL"
    LINUX_X64 = "LINUX_X64"
    LINUX_X64_MUSL = "LINUX_X64_MUSL"
    MACOS_ARM64 = "MACOS_ARM64"
    MACOS_ARM64_RUNNER = "MACOS_ARM64_RUNNER"
    MACOS_X64 = "MACOS_X64"
    RECIPE_SELECTION = "RECIPE_SELECTION"
    RUFF_NO_CACHE = "RUFF_NO_CACHE"
    RUNNER_TEMP = "RUNNER_TEMP"
    WINDOWS_ARM64 = "WINDOWS_ARM64"
    WINDOWS_X64 = "WINDOWS_X64"
    WINDOWS_X64_GNU = "WINDOWS_X64_GNU"


def parse_bool(raw: str | None, *, default: bool = False) -> bool:
    """Canonical boolean environment value parser."""
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return default if normalized == "" else False
    return False


def get_str(
    key: EnvKey,
    default: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    source = os.environ if env is None else env
    return source.get(key.value, default)


def get_str_or(
    key: EnvKey,
    default: str = "",
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if env is None else env
    value = source.get(key.value)
    return default if value is None else value


def get_required(
    key: EnvKey,
    *,
    context: str,
    env: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if env is None else env
    value = source.get(key.value, "")
    if not value:
        raise SystemExit(f"{context}: {key.value} must be set")
    return value


def flag(
    key: EnvKey,
    *,
    default: bool = False,
    env: Mapping[str, str] | None = None,
) -> bool:
    return parse_bool(get_str(key, env=env), default=default)


def snapshot() -> dict[str, str]:
    """Return a shallow copy of the current process environment."""
    return dict(os.environ)


def child_env(overrides: Mapping[EnvKey, str]) -> dict[str, str]:
    """Build a child-process environment dict with typed key overrides."""
    merged = dict(os.environ)
    for key, value in overrides.items():
        merged[key.value] = value
    return merged
