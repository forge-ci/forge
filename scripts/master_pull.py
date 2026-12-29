#!/usr/bin/env python3
"""Pull prebuilt Conan packages when possible and plan worker builds."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import _env  # noqa: E402
from _env import EnvKey  # noqa: E402


class ConanOs(Enum):
    WINDOWS = "Windows"
    LINUX = "Linux"
    MACOS = "Macos"


class ConanArch(Enum):
    X86_64 = "x86_64"
    ARMV8 = "armv8"


class Libc(Enum):
    NONE = ""
    GLIBC = "glibc"
    MUSL = "musl"


class GlibcFloor(Enum):
    V2_17 = "2.17"
    V2_28 = "2.28"


class MacosRunner(Enum):
    MACOS_15 = "macos-15"
    MACOS_26 = "macos-26"


class RecipeSelection(Enum):
    PLATFORM = "platform"
    EXACT = "exact"


# Linux -gnu lanes build inside a digest-pinned manylinux container so the
# package links against that image's glibc, not the runner's (README: "Linux
# glibc floor: 2.17, always"). 2.17 is the default and the rule; 2.28 is the
# documented exception for upstreams that cannot build against 2.17 (Qt 6).
DEFAULT_GLIBC_FLOOR = GlibcFloor.V2_17.value
LINUX_CONTAINERS: dict[GlibcFloor, dict[ConanArch, str]] = {
    GlibcFloor.V2_17: {
        ConanArch.X86_64: "quay.io/pypa/manylinux2014_x86_64@sha256:f6a6f153c9cf45470507ebbc27013e5db14ce21331b62fd2c540561f25e5f0a5",
        ConanArch.ARMV8: "quay.io/pypa/manylinux2014_aarch64@sha256:c10b5d2ce68a4426011b5b9b8492f01037b9d0fd2187ed1956b346aa42faeb17",
    },
    GlibcFloor.V2_28: {
        ConanArch.X86_64: "quay.io/pypa/manylinux_2_28_x86_64@sha256:4131ddd7acb9c6c966af02fe7e71edc51e078c2d41f475966697676430bfa2ae",
        ConanArch.ARMV8: "quay.io/pypa/manylinux_2_28_aarch64@sha256:abd1230aa9e4058a74b89d27cd14ba18c0db036d7bfe6e6f219a29ea63c24eb6",
    },
}

_OS_RECIPE_NAME: dict[ConanOs, str] = {
    ConanOs.MACOS: "darwin",
    ConanOs.LINUX: "linux",
    ConanOs.WINDOWS: "windows",
}
_ARCH_RECIPE_NAME: dict[ConanArch, str] = {
    ConanArch.X86_64: "x64",
    ConanArch.ARMV8: "arm64",
}


@dataclass(frozen=True)
class PlatformConfig:
    env_key: EnvKey
    platform: str
    runner: str
    conan_os: ConanOs
    conan_arch: ConanArch
    libc: Libc = Libc.NONE
    host_triplet: str = ""
    mingw: bool = False


@dataclass(frozen=True)
class SelectedRecipe:
    recipe_name: str
    recipe_path: str


@dataclass(frozen=True)
class ResolvedLane:
    config: PlatformConfig
    recipe: SelectedRecipe


@dataclass(frozen=True)
class WorkerRow:
    platform: str
    runner: str
    conan_os: ConanOs
    conan_arch: ConanArch
    container: str
    glibc_floor: str
    libc: Libc = Libc.NONE
    host_triplet: str = ""
    mingw: bool = False
    recipe_name: str | None = None
    recipe_path: str | None = None

    def to_matrix_dict(self) -> dict[str, str | bool]:
        entries: list[tuple[str, str | bool]] = [
            ("platform", self.platform),
            ("runner", self.runner),
            ("conan_os", self.conan_os.value),
            ("conan_arch", self.conan_arch.value),
            ("container", self.container),
            ("glibc_floor", self.glibc_floor),
        ]
        if self.libc is not Libc.NONE:
            entries.append(("libc", self.libc.value))
        if self.host_triplet:
            entries.append(("host_triplet", self.host_triplet))
        if self.mingw:
            entries.append(("mingw", True))
        if self.recipe_name is not None:
            entries.append(("recipe_name", self.recipe_name))
        if self.recipe_path is not None:
            entries.append(("recipe_path", self.recipe_path))
        return dict(entries)


PLATFORMS: tuple[PlatformConfig, ...] = (
    PlatformConfig(
        env_key=EnvKey.WINDOWS_X64,
        platform="windows-x64",
        runner="windows-2022",
        conan_os=ConanOs.WINDOWS,
        conan_arch=ConanArch.X86_64,
    ),
    PlatformConfig(
        env_key=EnvKey.WINDOWS_X64_GNU,
        platform="windows-x64-gnu",
        runner="windows-2022",
        conan_os=ConanOs.WINDOWS,
        conan_arch=ConanArch.X86_64,
        mingw=True,
    ),
    PlatformConfig(
        env_key=EnvKey.WINDOWS_ARM64,
        platform="windows-arm64",
        runner="windows-11-arm",
        conan_os=ConanOs.WINDOWS,
        conan_arch=ConanArch.ARMV8,
    ),
    PlatformConfig(
        env_key=EnvKey.LINUX_X64,
        platform="linux-x64",
        runner="ubuntu-24.04",
        conan_os=ConanOs.LINUX,
        conan_arch=ConanArch.X86_64,
        libc=Libc.GLIBC,
    ),
    PlatformConfig(
        env_key=EnvKey.LINUX_ARM64,
        platform="linux-arm64",
        runner="ubuntu-24.04-arm",
        conan_os=ConanOs.LINUX,
        conan_arch=ConanArch.ARMV8,
        libc=Libc.GLIBC,
    ),
    PlatformConfig(
        env_key=EnvKey.LINUX_X64_MUSL,
        platform="linux-x64-musl",
        runner="ubuntu-24.04",
        conan_os=ConanOs.LINUX,
        conan_arch=ConanArch.X86_64,
        libc=Libc.MUSL,
        host_triplet="x86_64-linux-musl",
    ),
    PlatformConfig(
        env_key=EnvKey.LINUX_ARM64_MUSL,
        platform="linux-arm64-musl",
        runner="ubuntu-24.04-arm",
        conan_os=ConanOs.LINUX,
        conan_arch=ConanArch.ARMV8,
        libc=Libc.MUSL,
        host_triplet="aarch64-linux-musl",
    ),
    PlatformConfig(
        env_key=EnvKey.MACOS_X64,
        platform="macos-x64",
        runner="macos-15-intel",
        conan_os=ConanOs.MACOS,
        conan_arch=ConanArch.X86_64,
    ),
    PlatformConfig(
        env_key=EnvKey.MACOS_ARM64,
        platform="macos-arm64",
        runner="macos-15",
        conan_os=ConanOs.MACOS,
        conan_arch=ConanArch.ARMV8,
    ),
)


def enabled(key: EnvKey) -> bool:
    return _env.flag(key)


def parse_glibc_floor(value: str | GlibcFloor | None) -> GlibcFloor:
    if isinstance(value, GlibcFloor):
        return value
    raw = (value or "").strip() or DEFAULT_GLIBC_FLOOR
    try:
        return GlibcFloor(raw)
    except ValueError as exc:
        allowed = sorted(item.value for item in GlibcFloor)
        raise SystemExit(f"glibc_floor must be one of {allowed}, got {raw!r}") from exc


def glibc_floor(value: str | None) -> str:
    return parse_glibc_floor(value).value


def parse_macos_runner(value: str | MacosRunner) -> MacosRunner:
    if isinstance(value, MacosRunner):
        return value
    try:
        return MacosRunner(value)
    except ValueError as exc:
        raise SystemExit("macos_arm64_runner must be macos-15 or macos-26") from exc


def parse_recipe_selection(value: str | RecipeSelection) -> RecipeSelection:
    if isinstance(value, RecipeSelection):
        return value
    try:
        return RecipeSelection(value)
    except ValueError as exc:
        raise SystemExit("recipe_selection must be platform or exact") from exc


def worker_row(
    config: PlatformConfig | ResolvedLane,
    floor: str | GlibcFloor,
    macos_runner: str | MacosRunner = MacosRunner.MACOS_15,
) -> WorkerRow:
    """Matrix row for a worker; every row carries container and glibc_floor."""
    parsed_floor = parse_glibc_floor(floor)
    parsed_runner = parse_macos_runner(macos_runner)
    if isinstance(config, ResolvedLane):
        plat = config.config
        recipe_name: str | None = config.recipe.recipe_name
        recipe_path: str | None = config.recipe.recipe_path
    else:
        plat = config
        recipe_name = None
        recipe_path = None

    runner = parsed_runner.value if plat.env_key is EnvKey.MACOS_ARM64 else plat.runner
    if plat.libc is Libc.GLIBC:
        container = LINUX_CONTAINERS[parsed_floor][plat.conan_arch]
        floor_str = parsed_floor.value
    else:
        container = ""
        floor_str = ""

    return WorkerRow(
        platform=plat.platform,
        runner=runner,
        conan_os=plat.conan_os,
        conan_arch=plat.conan_arch,
        container=container,
        glibc_floor=floor_str,
        libc=plat.libc,
        host_triplet=plat.host_triplet,
        mingw=plat.mingw,
        recipe_name=recipe_name,
        recipe_path=recipe_path,
    )


def select_recipe(
    name: str,
    recipe_path: str,
    config: PlatformConfig,
    selection: str | RecipeSelection = RecipeSelection.PLATFORM,
) -> SelectedRecipe:
    """Route platform-suffixed recipes to a real sibling, never relabel one."""
    mode = parse_recipe_selection(selection)
    if mode is RecipeSelection.EXACT:
        if not (Path(recipe_path) / "conanfile.py").is_file():
            raise SystemExit(f"missing exact producer recipe: {recipe_path}")
        return SelectedRecipe(recipe_name=name, recipe_path=recipe_path)
    suffix = re.search(r"-(darwin|linux|windows)-(x64|arm64)(-gnu|-musl)?$", name)
    if suffix is None:
        return SelectedRecipe(recipe_name=name, recipe_path=recipe_path)
    os_name = _OS_RECIPE_NAME[config.conan_os]
    arch = _ARCH_RECIPE_NAME[config.conan_arch]
    abi = ""
    if config.conan_os is ConanOs.LINUX:
        abi = "-musl" if config.libc is Libc.MUSL else "-gnu"
    elif config.mingw:
        abi = "-gnu"
    selected = f"{name[: suffix.start()]}-{os_name}-{arch}{abi}"
    path = Path(recipe_path)
    if path.name != name:
        raise SystemExit(f"Platform recipe {name!r} requires a same-named recipe directory: {path}")
    path = path.with_name(selected)
    if not (path / "conanfile.py").is_file():
        raise SystemExit(
            f"{config.platform}: missing platform recipe {path}/conanfile.py; "
            "provide the matching recipe variant for this enabled lane"
        )
    return SelectedRecipe(recipe_name=selected, recipe_path=str(path))


def run(args: list[str], *, env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess[str]:
    print("+ " + shlex.join(args), flush=True)
    return subprocess.run(args, check=check, text=True, encoding="utf-8", errors="replace", env=env)


def tar_directory(source: Path, destination: Path) -> None:
    if destination.exists():
        destination.unlink()
    with tarfile.open(destination, "w:gz", compresslevel=9) as archive:
        for path in sorted(source.rglob("*")):
            archive.add(path, arcname=path.relative_to(source))


def write_output(name: str, value: str) -> None:
    output = _env.get_str(EnvKey.GITHUB_OUTPUT)
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    else:
        print(f"{name}={value}")


def main() -> None:
    runner_choices = tuple(item.value for item in MacosRunner)
    selection_choices = tuple(item.value for item in RecipeSelection)
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--recipe-path", required=True)
    parser.add_argument("--build-type", required=True)
    parser.add_argument("--glibc-floor", default=_env.get_str(EnvKey.GLIBC_FLOOR))
    parser.add_argument(
        "--options",
        default=_env.get_str_or(EnvKey.CONAN_OPTIONS),
        help="whitespace-separated Conan options, each passed as -o",
    )
    parser.add_argument(
        "--macos-arm64-runner",
        default=_env.get_str_or(EnvKey.MACOS_ARM64_RUNNER, MacosRunner.MACOS_15.value),
        choices=runner_choices,
    )
    parser.add_argument(
        "--recipe-selection",
        default=_env.get_str_or(EnvKey.RECIPE_SELECTION, RecipeSelection.PLATFORM.value),
        choices=selection_choices,
    )
    args = parser.parse_args()
    macos_runner = parse_macos_runner(args.macos_arm64_runner)
    recipe_selection = parse_recipe_selection(args.recipe_selection)
    floor = parse_glibc_floor(args.glibc_floor)
    option_args = [arg for opt in args.options.split() for arg in ("-o", opt)]

    enabled_platforms = [config for config in PLATFORMS if enabled(config.env_key)]
    if not enabled_platforms:
        raise SystemExit("At least one platform must be enabled")

    # Resolve all lanes before invoking Conan, including delegated Linux lanes.
    resolved_lanes = [
        ResolvedLane(
            config=config,
            recipe=select_recipe(args.name, args.recipe_path, config, recipe_selection),
        )
        for config in enabled_platforms
    ]

    missing: list[ResolvedLane] = []
    artifact_root = Path("forge-prebuilt")
    shutil.rmtree(artifact_root, ignore_errors=True)
    artifact_root.mkdir(parents=True, exist_ok=True)

    for lane in resolved_lanes:
        config = lane.config
        recipe = lane.recipe
        platform = config.platform
        if config.libc is Libc.MUSL:
            print(f"{platform}: musl targets are delegated to native workers")
            missing.append(lane)
            continue
        if config.libc is Libc.GLIBC:
            # A cached or remote binary was built against an unknown glibc;
            # the worker pulls or builds inside the floor container and
            # measures the result.
            print(f"{platform}: glibc targets are delegated to containerised workers")
            missing.append(lane)
            continue

        conan_home = Path(".conan-master") / platform
        env = _env.child_env({EnvKey.CONAN_HOME: str(conan_home.resolve())})

        run(["conan", "profile", "detect", "--force"], env=env)
        run(
            [
                "conan",
                "export",
                recipe.recipe_path,
                "--name",
                recipe.recipe_name,
                "--version",
                args.version,
            ],
            env=env,
        )

        install = run(
            [
                "conan",
                "install",
                "--requires",
                f"{recipe.recipe_name}/{args.version}",
                "-s",
                f"os={config.conan_os.value}",
                "-s",
                f"arch={config.conan_arch.value}",
                "-s",
                f"build_type={args.build_type}",
                "--build=never",
                *option_args,
            ],
            env=env,
            check=False,
        )

        if install.returncode != 0:
            print(f"{platform}: no prebuilt package available; delegating to worker")
            missing.append(lane)
            continue

        package_output = artifact_root / platform / "package"
        run(
            [
                "python",
                "forge/scripts/export_conan_package.py",
                "--name",
                recipe.recipe_name,
                "--version",
                args.version,
                "--output",
                str(package_output),
            ],
            env=env,
        )

        archive_path = artifact_root / f"forge-{recipe.recipe_name}-{args.version}-{platform}.tar.gz"
        tar_directory(package_output.parent, archive_path)
        print(f"{platform}: uploaded from prebuilt package cache")

    matrix = {"include": [worker_row(lane, floor, macos_runner).to_matrix_dict() for lane in missing]}
    write_output("matrix", json.dumps(matrix, separators=(",", ":")))
    write_output("has_builds", "true" if missing else "false")


if __name__ == "__main__":
    main()
