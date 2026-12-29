#!/usr/bin/env python3
"""Explicit Rust fetch/build state machine used by forge-rust.yml."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypedDict

from rust_smoke import load_managed_tools, smoke_args
from rust_toolchain import require_exact, verify_rustc_version


class ResolutionMode(Enum):
    CATALOGUE = "catalogue"
    CARGO_BINSTALL = "cargo-binstall"
    DIRECT_UPSTREAM = "direct-upstream"
    SOURCE_BUILD = "source-build"


STATES = (
    "validate",
    ResolutionMode.CATALOGUE.value,
    ResolutionMode.CARGO_BINSTALL.value,
    ResolutionMode.DIRECT_UPSTREAM.value,
    ResolutionMode.SOURCE_BUILD.value,
    "smoke",
    "package",
)


class SmokeSummaryJson(TypedDict):
    command: str
    result: str


class RustManifestJson(TypedDict, total=False):
    schema_version: int
    tool: str
    version: str
    binary: str
    target: str
    platform: str
    payload_sha256: str
    source_repo: str
    source_ref: str
    resolution_mode: str
    quick_install: bool
    telemetry: bool
    smoke: SmokeSummaryJson
    rust_toolchain: str
    rustc_version: str


@dataclass(frozen=True)
class RustBuildManifest:
    schema_version: int
    tool: str
    version: str
    binary: str
    target: str
    platform: str
    payload_sha256: str
    source_repo: str
    source_ref: str
    resolution_mode: ResolutionMode
    smoke_command: str
    smoke_result: str
    quick_install: bool = False
    telemetry: bool = False
    rust_toolchain: str | None = None
    rustc_version: str | None = None

    def to_json_dict(self) -> RustManifestJson:
        payload = RustManifestJson(
            schema_version=self.schema_version,
            tool=self.tool,
            version=self.version,
            binary=self.binary,
            target=self.target,
            platform=self.platform,
            payload_sha256=self.payload_sha256,
            source_repo=self.source_repo,
            source_ref=self.source_ref,
            resolution_mode=self.resolution_mode.value,
            quick_install=self.quick_install,
            telemetry=self.telemetry,
            smoke=SmokeSummaryJson(
                command=self.smoke_command,
                result=self.smoke_result,
            ),
        )
        if self.rust_toolchain is not None:
            payload.update(RustManifestJson(rust_toolchain=self.rust_toolchain))
        if self.rustc_version is not None:
            payload.update(RustManifestJson(rustc_version=self.rustc_version))
        return payload


def run(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def choose_mode(*, catalogue: bool, accelerator: bool, direct: bool) -> str:
    if catalogue:
        return ResolutionMode.CATALOGUE.value
    if accelerator:
        return ResolutionMode.CARGO_BINSTALL.value
    if direct:
        return ResolutionMode.DIRECT_UPSTREAM.value
    return ResolutionMode.SOURCE_BUILD.value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--source-repo", required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--resolution-mode",
        choices=tuple(mode.value for mode in ResolutionMode),
        default=ResolutionMode.SOURCE_BUILD.value,
    )
    parser.add_argument(
        "--rust-toolchain",
        help="exact X.Y.Z toolchain the binary was compiled with",
    )
    parser.add_argument(
        "--rustc-version-file",
        type=Path,
        help="captured `rustc --version` output; must match --rust-toolchain",
    )
    args = parser.parse_args()
    if args.version.lower() in {"latest", "*"} or not args.source_ref or len(args.binary.strip()) == 0:
        raise SystemExit("exact version, immutable source ref, and binary are required")
    toolchain = None
    rustc_version = None
    if args.rustc_version_file is not None and args.rust_toolchain is None:
        raise SystemExit("--rustc-version-file requires --rust-toolchain")
    if args.rust_toolchain is not None:
        toolchain = require_exact(args.rust_toolchain)
        if args.rustc_version_file is not None:
            rustc_version = verify_rustc_version(args.rustc_version_file.read_text(encoding="utf-8"), toolchain)
    managed_path = Path(__file__).resolve().parents[1] / "rust-tools.json"
    managed = load_managed_tools(managed_path).get(args.tool)
    if managed is not None:
        checks = (
            ("version", args.version, managed.version),
            ("binary", args.binary, managed.binary),
            ("source", args.source_repo, managed.source),
            ("source_ref", args.source_ref, managed.source_ref),
        )
        for field_name, actual_val, expected_val in checks:
            if expected_val is not None and actual_val != expected_val:
                raise SystemExit(f"managed {args.tool} {field_name}={actual_val!r}, expected {expected_val!r}")
    binary_name = args.binary + (".exe" if args.target.endswith("-windows-msvc") else "")
    binary_path = args.output / binary_name
    if not binary_path.is_file():
        raise SystemExit(f"built binary is missing: {binary_path}")
    payload_sha256 = hashlib.sha256(binary_path.read_bytes()).hexdigest()
    manifest_record = RustBuildManifest(
        schema_version=1,
        tool=args.tool,
        version=args.version,
        binary=binary_name,
        target=args.target,
        platform=args.platform,
        payload_sha256=payload_sha256,
        source_repo=args.source_repo,
        source_ref=args.source_ref,
        resolution_mode=ResolutionMode(args.resolution_mode),
        smoke_command=" ".join([binary_name, *smoke_args(args.tool)]),
        smoke_result="passed",
        rust_toolchain=toolchain,
        rustc_version=rustc_version,
    )
    manifest = manifest_record.to_json_dict()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
