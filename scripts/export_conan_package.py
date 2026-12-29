#!/usr/bin/env python3
"""Copy the package folder produced by `conan create` into an artifact folder."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypedDict


class _ConanListField(Enum):
    LOCAL_CACHE = "Local Cache"
    REVISIONS = "revisions"
    PACKAGES = "packages"


class ExportManifestJson(TypedDict):
    recipe_ref: str
    package_ref: str
    package_path: str


@dataclass(frozen=True)
class ConanPackageRef:
    recipe_ref: str
    recipe_revision_id: str
    package_id: str
    package_revision_id: str

    def format_ref(self) -> str:
        return f"{self.recipe_ref}#{self.recipe_revision_id}:{self.package_id}#{self.package_revision_id}"


@dataclass(frozen=True)
class ExportManifest:
    recipe_ref: str
    package_ref: str
    package_path: str

    def to_json_dict(self) -> ExportManifestJson:
        return ExportManifestJson(
            recipe_ref=self.recipe_ref,
            package_ref=self.package_ref,
            package_path=self.package_path,
        )


def _as_entries(value: object) -> tuple[tuple[str, object], ...]:
    if not isinstance(value, Mapping):
        return ()
    return tuple((str(k), v) for k, v in value.items())


def _lookup(value: object, key: str) -> object:
    if not isinstance(value, Mapping):
        return None
    return value.get(key)


def _field(value: object, key: _ConanListField) -> object:
    return _lookup(value, key.value)


def run_json(args: list[str]) -> object:
    result = subprocess.run(args, check=True, text=True, encoding="utf-8", errors="replace", capture_output=True)
    parsed: object = json.loads(result.stdout)
    if not isinstance(parsed, Mapping):
        raise RuntimeError(f"Expected JSON object from {shlex.join(args)}")
    return parsed


def first_package_ref(data: object, recipe_ref: str) -> str:
    local_cache = _field(data, _ConanListField.LOCAL_CACHE)
    recipe_entry = _lookup(local_cache, recipe_ref)
    revisions = _as_entries(_field(recipe_entry, _ConanListField.REVISIONS))
    for recipe_revision_id, recipe_revision in revisions:
        package_entries = _as_entries(_field(recipe_revision, _ConanListField.PACKAGES))
        for package_id, package_data in package_entries:
            package_revisions = _as_entries(_field(package_data, _ConanListField.REVISIONS))
            for package_revision_id, _ in package_revisions:
                ref = ConanPackageRef(
                    recipe_ref=recipe_ref,
                    recipe_revision_id=recipe_revision_id,
                    package_id=package_id,
                    package_revision_id=package_revision_id,
                )
                return ref.format_ref()
    raise RuntimeError(f"No local package found for {recipe_ref}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", default="forge-output/package")
    args = parser.parse_args()

    recipe_ref = f"{args.name}/{args.version}"
    package_list = run_json(["conan", "list", f"{recipe_ref}#*:*#*", "--format=json"])
    package_ref = first_package_ref(package_list, recipe_ref)
    package_path = Path(
        subprocess.run(
            ["conan", "cache", "path", package_ref],
            check=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        ).stdout.strip()
    )

    output = Path(args.output)
    if output.exists():
        shutil.rmtree(output)
    # Preserve symlinks rather than dereferencing. Recipes that
    # vendor system trees (Apple SDKs, framework Resources/, etc.)
    # routinely ship recursive symlinks — e.g. the macOS SDK ships
    # a Ruby framework whose Headers/ directory contains a `ruby`
    # symlink that loops back on itself. Dereferencing those hits
    # "[Errno 62] Too many levels of symbolic links" and aborts the
    # entire artifact export. With symlinks=True the link is copied
    # verbatim and consumers can follow it (or not) at their own
    # discretion.
    shutil.copytree(package_path, output, symlinks=True)

    manifest_record = ExportManifest(
        recipe_ref=recipe_ref,
        package_ref=package_ref,
        package_path=str(package_path),
    )
    manifest = output.parent / "manifest.json"
    manifest.write_text(
        json.dumps(manifest_record.to_json_dict(), indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Exported {package_ref} from {package_path} to {output}")


if __name__ == "__main__":
    main()
