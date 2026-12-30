"""Exercise the real Forge gate, including Soldr's pinned Ruff (#41)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("ci", ["true", "false"])
def test_issue_41_lint_reuse(tmp_path: Path, ci: str) -> None:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "tests").mkdir()
    shutil.copytree(ROOT / ".pyrighter", repo / ".pyrighter")
    for name in ("lint.py", "_env.py"):
        shutil.copy(ROOT / "scripts" / name, scripts)
    config = repo / "pyproject.toml"
    shutil.copy(ROOT / config.name, config)
    discovery = repo / "__pycache__"
    discovery.mkdir()
    (repo / ".gitignore").write_text("__pycache__/\n")
    candidates = [repo / ".py", repo / ".pyi", discovery / "hidden.py"]
    for candidate in candidates:
        candidate.write_text("value = 1\n")
    source = scripts / "example.py"
    source.write_text("value = 1\n")
    (repo / "imports.py").write_text("import assets\nimport pytest\n\nprint(assets, pytest)\n")
    runner = tmp_path / "runner"
    runner.mkdir()
    env = dict(os.environ, CI=ci, RUNNER_TEMP=str(runner))

    def run(*args: str, failure: bool = False) -> str:
        result = subprocess.run(
            [sys.executable, "scripts/lint.py", *args],
            cwd=repo,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            timeout=260,
            check=False,
        )
        print(result.stdout)
        assert (result.returncode != 0) == failure, result.stdout
        return result.stdout

    assert "$ soldr lint" in run()
    warm = run()
    assert "cache hit" in warm and "$ soldr lint" not in warm
    assert "pyrighter --baselinemode lock" in warm

    # Soldr discovers Cargo.toml above the checkout. A manifest change can
    # redirect its Ruff checks, then just the external file can change.
    external = tmp_path / "external"
    external.mkdir()
    outside = external / "outside.py"
    outside.write_text("value = x\n")
    manifest = tmp_path / "Cargo.toml"
    manifest.write_text('[workspace]\n[workspace.metadata.soldr.lint.python]\npaths = ["../external"]\n')

    def check_external_failure() -> None:
        for args in (("--no-cache",), ()):
            result = run(*args, failure=True)
            assert "outside.py" in result and "F821" in result

    check_external_failure()
    outside.write_text("value = 1\n")
    assert "$ soldr lint" in run()
    outside.write_text("value = y\n")
    check_external_failure()
    manifest.rename(tmp_path / "inactive.toml")

    for candidate in candidates:
        candidate.write_text("value = x\n")
        changed = run(failure=True)
        assert "$ soldr lint" in changed and "F821" in changed and candidate.name in changed
        candidate.write_text("value = 1\n")
    # Ruff groups assets with third-party imports until a local directory exists.
    assets = repo / "assets"
    assets.mkdir()
    (assets / "README.md").write_text("No Python sources here.")
    changed = run(failure=True)
    assert "$ soldr lint" in changed and "I001" in changed
    assets.rename(tmp_path / "assets")
    assert "$ soldr lint" in run("--no-cache")
    config.write_text(config.read_text() + "\n# Configuration edit\n")
    assert "$ soldr lint" in run()
    # Copy genuine successful state into the checkout, then start a fresh job.
    shutil.copytree(runner, repo / ".cache")
    env["RUNNER_TEMP"] = str(tmp_path / "next")
    (tmp_path / "next").mkdir()
    assert "$ soldr lint" in run()
    stamp = source.stat()
    source.write_text("value = x\n")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert "F821" in run(failure=True)
    assert "F821" in run(failure=True)


def test_issue_41_producers() -> None:
    workflow = (ROOT / ".github/workflows/forge-rust.yml").read_text()
    build = yaml.safe_load(workflow)["jobs"]["build"]
    steps = build["steps"]
    pin = "${{ inputs.rust_toolchain }}"
    assert build["env"]["RUSTUP_TOOLCHAIN"] == pin
    setup = next(step for step in steps if step.get("uses", "").startswith("forge-ci/setup-soldr@"))
    target = next(step for step in steps if step.get("uses", "").startswith("dtolnay/rust-toolchain@"))
    native = next(step for step in steps if step.get("working-directory") == "source")
    assert setup["with"]["toolchain"] == target["with"]["toolchain"] == pin
    assert setup["with"]["lockfile"] == "source/Cargo.lock"
    assert setup["with"]["target-dir"] == "source/target"
    assert native["env"]["CARGO_TARGET_DIR"] == "${{ github.workspace }}/source/target"
    guard = next(step for step in steps if step.get("name") == "Verify native cache inputs")
    checkout = next(step for step in steps if step.get("with", {}).get("path") == "source")
    assert steps.index(checkout) < steps.index(guard) < steps.index(setup)
    assert guard["if"] == setup["if"]
    assert (
        setup["with"]["scope"]
        == setup["with"]["cache-key-suffix"]
        == "forge-${{ inputs.source_ref }}-${{ matrix.target }}"
    )
    assert target["with"]["targets"] == "${{ matrix.target }}"
    assert setup["if"] == target["if"] == native["if"] == "matrix.container == ''"
    assert steps.index(setup) < steps.index(target) < steps.index(native)
    commands = native["run"]
    verify = f'rust_toolchain.py verify --toolchain "{pin}"'
    assert commands.index("soldr rustc --version") < commands.index(verify) < commands.index("soldr cargo build")
    assert workflow.count("soldr cargo build --locked --release") == 2
    assert workflow.count("soldr rustc --version") == 2


def test_issue_41_tool_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import lint

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(lint, "ROOT", repo)
    config = repo / "pyproject.toml"
    shutil.copy(ROOT / config.name, config)
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setenv("PATH", str(tools))
    for name in ("soldr", "uv"):
        path = tools / name
        path.write_bytes(b"version1")
        path.chmod(0o755)
    assert lint._fingerprint() is None  # No checkout boundary.
    (repo / ".git").mkdir()
    manifest = repo / "Cargo.toml"
    manifest.write_text("[workspace]\n")
    assert lint._fingerprint() is None
    manifest.rename(tmp_path / "Cargo.toml")
    assert lint._fingerprint() is None
    (tmp_path / "Cargo.toml").rename(tmp_path / "inactive.toml")
    # The second default Ruff source root is src/. A directory alone counts.
    src = repo / "src"
    src.mkdir()
    before = lint._fingerprint()
    (src / "assets").mkdir()
    original = lint._fingerprint()
    assert before and original and before != original
    (tools / "soldr").write_bytes(b"version2")
    assert lint._fingerprint() != original
    monkeypatch.setenv("RUNNER_TEMP", str(repo / ".cache"))
    assert lint._marker() is None
    settings = config.read_text()
    config.write_text(settings.replace("respect-gitignore = false", "respect-gitignore = true"))
    assert lint._fingerprint() is None
    for option in ('src = ["../external"]', 'extend-include = ["*.custom"]'):
        config.write_text(settings.replace("[tool.ruff]", "[tool.ruff]\n" + option))
        assert lint._fingerprint() is None
    config.write_text(settings.replace('"E4"', '"EXE"'))
    assert lint._fingerprint() is None
    config.write_text(settings)
    assert lint._fingerprint()
    (src / ".ruff.toml").write_text("line-length = 90")
    assert lint._fingerprint() is None


def test_issue_41_cache_inputs(tmp_path: Path) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/forge-rust.yml").read_text())
    steps = workflow["jobs"]["build"]["steps"]
    check = next(step["run"] for step in steps if step.get("name") == "Verify native cache inputs")
    (tmp_path / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    repo = tmp_path / "source"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=repo, encoding="utf-8").strip()

    git("init", "-q")
    lock = repo / "Cargo.lock"
    lock.write_text("version = 4\n")
    git("add", "Cargo.lock")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    ref = git("rev-parse", "HEAD")

    def accepted(tool: str = "fixture", revision: str = ref) -> bool:
        env = dict(os.environ, SOURCE_REPO="example/fixture", SOURCE_REF=revision, TOOL=tool)
        return subprocess.run(["bash", "-c", check], env=env, cwd=tmp_path, check=False).returncode == 0

    assert accepted()
    assert not accepted("cargo-chef")
    assert not accepted(revision="0" * 40)
    lock.write_text("version = 3\n")
    assert not accepted()
    lock.write_text("version = 4\n")
    target = repo / "target"
    target.mkdir()
    assert not accepted()
    target.rename(tmp_path / "outside")
    assert accepted()
    lock.rename(tmp_path / "Cargo.lock")
    assert not accepted()
    lock.symlink_to(tmp_path / "Cargo.lock")
    assert not accepted()
