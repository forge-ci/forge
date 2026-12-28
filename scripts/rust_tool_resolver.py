#!/usr/bin/env python3
"""Tier-0 resolver for soldr-toolchain v1 catalogues.

Only the standard library is used so this module can bootstrap cargo-binstall
itself. URL fallback is permitted only for URLs carrying the same digest;
checksum failures are terminal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse


class _CatalogField(Enum):
    TOOLS = "tools"
    NAME = "name"
    DESCRIPTOR = "descriptor"
    URL = "url"
    URLS = "urls"
    SHA256 = "sha256"
    RELEASES = "releases"
    VERSION = "version"
    PLATFORMS = "platforms"
    PLATFORM = "platform"
    FILENAME = "filename"
    SIZE_BYTES = "size_bytes"
    SOURCE = "source"


class ResolvedAssetJson(TypedDict):
    tool: str
    version: str
    platform: str
    filename: str
    urls: list[str]
    sha256: str
    size_bytes: int | None
    source: object


@dataclass(frozen=True)
class DescriptorRef:
    url: str
    sha256: str


@dataclass(frozen=True)
class IndexTool:
    name: str
    descriptor: DescriptorRef | None


@dataclass(frozen=True)
class PlatformAsset:
    platform: str
    sha256: str
    urls: tuple[str, ...]
    filename: str
    size_bytes: int | None


@dataclass(frozen=True)
class ReleaseEntry:
    version: str
    platforms: tuple[PlatformAsset, ...]
    source: object


@dataclass(frozen=True)
class ResolvedAsset:
    tool: str
    version: str
    platform: str
    filename: str
    urls: tuple[str, ...]
    sha256: str
    size_bytes: int | None
    source: object

    def to_json_dict(self) -> ResolvedAssetJson:
        return ResolvedAssetJson(
            tool=self.tool,
            version=self.version,
            platform=self.platform,
            filename=self.filename,
            urls=list(self.urls),
            sha256=self.sha256,
            size_bytes=self.size_bytes,
            source=self.source,
        )


def _field(value: object, key: _CatalogField) -> object:
    if not isinstance(value, Mapping):
        return None
    return value.get(key.value)


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _as_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_index_tools(raw: object) -> tuple[IndexTool, ...]:
    tools: list[IndexTool] = []
    for item in _as_list(_field(raw, _CatalogField.TOOLS)):
        name = _as_str(_field(item, _CatalogField.NAME))
        if not name:
            continue
        desc_obj = _field(item, _CatalogField.DESCRIPTOR)
        desc_url = _as_str(_field(desc_obj, _CatalogField.URL))
        desc_sha = _as_str(_field(desc_obj, _CatalogField.SHA256))
        descriptor = DescriptorRef(url=desc_url, sha256=desc_sha) if desc_url and desc_sha else None
        tools.append(IndexTool(name=name, descriptor=descriptor))
    return tuple(tools)


def _parse_releases(raw: object) -> tuple[ReleaseEntry, ...]:
    releases: list[ReleaseEntry] = []
    for rel in _as_list(_field(raw, _CatalogField.RELEASES)):
        version = _as_str(_field(rel, _CatalogField.VERSION))
        if not version:
            continue
        platforms: list[PlatformAsset] = []
        for row in _as_list(_field(rel, _CatalogField.PLATFORMS)):
            plat = _as_str(_field(row, _CatalogField.PLATFORM))
            if not plat:
                continue
            digest = _as_str(_field(row, _CatalogField.SHA256)) or ""
            raw_urls = [u for u in _as_list(_field(row, _CatalogField.URLS)) if isinstance(u, str) and u]
            if not raw_urls:
                single = _as_str(_field(row, _CatalogField.URL))
                if single:
                    raw_urls = [single]
            filename = _as_str(_field(row, _CatalogField.FILENAME)) or (
                Path(urlparse(raw_urls[0]).path).name if raw_urls else ""
            )
            size_bytes = _as_int(_field(row, _CatalogField.SIZE_BYTES))
            platforms.append(
                PlatformAsset(
                    platform=plat,
                    sha256=digest,
                    urls=tuple(raw_urls),
                    filename=filename,
                    size_bytes=size_bytes,
                )
            )
        releases.append(
            ReleaseEntry(
                version=version,
                platforms=tuple(platforms),
                source=_field(rel, _CatalogField.SOURCE),
            )
        )
    return tuple(releases)


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve(index_url: str, tool: str, version: str, platform: str) -> ResolvedAsset:
    tools = _parse_index_tools(json.loads(_get(index_url)))
    index_tool = next((item for item in tools if item.name == tool), None)
    if index_tool is None:
        raise ValueError(f"tool {tool!r} is not in the v1 index")
    if index_tool.descriptor is None:
        raise ValueError(f"tool {tool!r} has no verified descriptor")
    raw = _get(index_tool.descriptor.url)
    if _sha(raw) != index_tool.descriptor.sha256:
        raise ValueError(f"descriptor sha256 mismatch for {tool}")
    releases = _parse_releases(json.loads(raw))
    release = next((r for r in releases if r.version == version), None)
    if release is None:
        raise ValueError(f"exact version {version!r} is not catalogued for {tool}")
    candidates = [p for p in release.platforms if p.platform == platform]
    if len(candidates) != 1:
        raise ValueError(f"expected one {tool}/{version}/{platform} row, found {len(candidates)}")
    row = candidates[0]
    if not row.sha256 or len(row.sha256) != 64 or not row.urls:
        raise ValueError("catalogue row must contain a sha256 and at least one URL")
    for url in row.urls:
        if urlparse(url).scheme != "https":
            raise ValueError(f"catalogue URL is not HTTPS: {url}")
    return ResolvedAsset(
        tool=tool,
        version=version,
        platform=platform,
        filename=row.filename,
        urls=row.urls,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        source=release.source,
    )


def fetch(metadata: ResolvedAsset, output: Path) -> Path:
    expected = metadata.sha256
    with tempfile.TemporaryDirectory(prefix="forge-rust-") as temp:
        archive = Path(temp) / metadata.filename
        last: Exception | None = None
        for url in metadata.urls:
            try:
                data = _get(url)
                actual = _sha(data)
                if actual != expected:
                    raise ValueError(f"asset sha256 mismatch: expected {expected}, got {actual}")
                archive.write_bytes(data)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(data)
                return output
            except urllib.error.URLError as exc:
                last = exc
        raise RuntimeError(f"all same-digest URLs failed: {last}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--index-url", required=True)
    parser.add_argument("--tool", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = resolve(args.index_url, args.tool, args.version, args.platform)
    print(json.dumps(result.to_json_dict(), sort_keys=True) if args.json else result.urls[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
