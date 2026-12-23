"""Focused tests for reproducible workflow contracts (U1-U9)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from nvim_forge.adapters import CommandRunner, minimal_env
from nvim_forge.adapters.nvim_pilot import EXPECTED_SKILLS, NvimPilotAdapter
from nvim_forge.config import AppConfig, ToolPaths
from nvim_forge.errors import (
    EXIT_ENVIRONMENT,
    EXIT_OK,
    EXIT_TEST,
    EnvironmentProblemError,
    PathSafetyError,
    UsageError,
)
from nvim_forge.result import Result
from nvim_forge.scaffolding.manifest import load_template
from nvim_forge.scaffolding.naming import normalize_names
from nvim_forge.scaffolding.render import render_project
from nvim_forge.workflows import build as build_mod
from nvim_forge.workflows import isolated_env as isolated_mod
from nvim_forge.workflows.doctor import run_doctor
from nvim_forge.workflows.publish import run_publish
from nvim_forge.workflows.release_source import (
    ReleaseSourceError,
    build_commit_source_archive,
    resolve_release_source,
    revalidate_release_source,
)
from nvim_forge.workflows.sync import run_sync
from nvim_forge.workflows.test_runner import run_test


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def _minimal_project(root: Path) -> Path:
    project = root / "demo.nvim"
    (project / "lua" / "demo").mkdir(parents=True)
    (project / "lua" / "demo" / "init.lua").write_text("return {}\n", encoding="utf-8")
    (project / "lux.toml").write_text(
        'package = "demo"\nversion = "0.1.0"\nlua = ">=5.1"\n\n'
        '[source]\nurl = "https://github.com/OWNER/demo/archive/refs/tags/$(REF).tar.gz"\n\n'
        '[build]\ntype = "builtin"\n\n[build.modules]\ndemo = "lua/demo/init.lua"\n',
        encoding="utf-8",
    )
    return project


def test_sync_creates_lock_and_install_state_without_lx_for_invalid_manifest(
    tmp_path: Path,
) -> None:
    project = _minimal_project(tmp_path)
    marker = tmp_path / "lx-called"
    lx = _write_exec(
        tmp_path / "lx",
        f"""
import json, pathlib, sys
pathlib.Path({str(marker)!r}).write_text("called")
if "--version" in sys.argv:
    print("lux-cli 0.55.10")
    sys.exit(0)
root = pathlib.Path.cwd()
lock = root / "lux.lock"
if not lock.exists():
    lock.write_text(json.dumps({{"version": "2.0.0"}}))
(root / ".lux" / "5.1" / "dep" / "src").mkdir(parents=True, exist_ok=True)
print("ok")
""",
    )
    env = minimal_env(dict(os.environ))
    config = AppConfig(
        cwd=project,
        env=env,
        tools=ToolPaths(nvim=None, lx=str(lx), git=None, nvim_pilot=None),
    )
    first = run_sync(config)
    assert first.ok
    assert first.data is not None
    assert first.data["schema"] == "nvim-forge.sync/v1"
    assert first.data["lock_changed"] is True
    assert first.data["installed"] is True
    assert "smoke" in first.data["next_step"]
    lock_bytes = (project / "lux.lock").read_bytes()
    second = run_sync(config)
    assert second.ok
    assert second.data is not None
    assert second.data["lock_changed"] is False
    assert (project / "lux.lock").read_bytes() == lock_bytes

    marker.unlink()
    bad = tmp_path / "bad.nvim"
    bad.mkdir()
    (bad / "lux.toml").write_text('package = "x"\n', encoding="utf-8")
    with pytest.raises(UsageError) as excinfo:
        run_sync(AppConfig(cwd=bad, env=env, tools=config.tools))
    assert excinfo.value.code == "sync_manifest_invalid"
    assert not marker.exists()

    missing = AppConfig(
        cwd=project,
        env=env,
        tools=ToolPaths(nvim=None, lx=None, git=None, nvim_pilot=None),
    )
    with pytest.raises(EnvironmentProblemError) as excinfo2:
        run_sync(missing)
    assert excinfo2.value.code == "lx_missing"
    assert excinfo2.value.exit_code == EXIT_ENVIRONMENT

    other = _minimal_project(tmp_path / "other")
    outside = tmp_path / "outside"
    outside.mkdir()
    (other / ".lux").symlink_to(outside)
    with pytest.raises(PathSafetyError):
        run_sync(AppConfig(cwd=other, env=env, tools=config.tools))


def test_discover_lux_paths_only_target_profile_and_runtime_group(tmp_path: Path) -> None:
    project = _minimal_project(tmp_path)
    profile = project / ".lux" / "5.1"
    runtime = profile / "abc-dkjson@2.11-1"
    (runtime / "src").mkdir(parents=True)
    test_dep = profile / "test_dependencies" / "5.1" / "f00d-mini@1"
    (test_dep / "src").mkdir(parents=True)
    build_dep = profile / "build_dependencies" / "5.1" / "dead-build@1"
    (build_dep / "src").mkdir(parents=True)
    other_profile = project / ".lux" / "5.2" / "ffff-other@1"
    (other_profile / "src").mkdir(parents=True)
    lua_paths, _c_paths = isolated_mod.discover_lux_paths(project)
    text = "\n".join(lua_paths)
    assert "dkjson" in text and "mini" in text
    assert "build_dependencies" not in text and "other@1" not in text
    runtime_only, _ = isolated_mod.discover_lux_paths(project, include_test_deps=False)
    assert "mini" not in "\n".join(runtime_only)
    isolated = isolated_mod.create_isolated_env(
        project,
        base_env={"PATH": os.environ.get("PATH", "")},
        include_test_deps=False,
    )
    try:
        assert isolated.env.get("NVIM_FORGE_RUNTIME_ONLY") == "1"
        assert "mini" not in isolated.env.get("LUA_PATH", "")
    finally:
        isolated.cleanup()


def test_ci_matrix_checker_rejects_missing_platform(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "check_ci_matrix.py"
    spec = importlib.util.spec_from_file_location("check_ci_matrix", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (
        module.check_workflow(Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml")
        == []
    )
    broken = tmp_path / "ci.yml"
    text = (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    broken.write_text(
        text.replace("windows-latest", "ubuntu-latest").replace("macos-14", "ubuntu-latest"),
        encoding="utf-8",
    )
    problems = module.check_workflow(broken)
    assert any("macOS" in problem or "Windows" in problem for problem in problems)


def test_doctor_reports_isolated_startup_failure(tmp_path: Path) -> None:
    home = tmp_path / "realhome"
    project = tmp_path / "project"
    project.mkdir()
    launcher = _write_exec(
        tmp_path / "nvim",
        f"""
import json, os, sys
joined = " ".join(sys.argv[1:])
required = {str(home)!r}
if "--version" in sys.argv:
    print("NVIM v0.11.0")
    sys.exit(0)
if "vim.json.encode(info)" in joined:
    print(json.dumps({{"version": {{"major": 0, "minor": 11, "patch": 0}},
        "jit": "LuaJIT 2.1", "lua_version": "Lua 5.1", "api_level": 13,
        "has_uv": True, "has_0_10": True, "has_0_9": True,
        "has_unix": True, "has_win32": False, "cpath": ""}}))
    sys.exit(0)
if os.environ.get("HOME") != required:
    sys.stderr.write("launcher requires original HOME\\n")
    sys.exit(1)
print("ok")
""",
    )
    lx = _write_exec(tmp_path / "lx", 'print("lux-cli 0.55.10")\n')
    config = AppConfig(
        cwd=project,
        env={"PATH": "", "HOME": str(home)},
        tools=ToolPaths(nvim=str(launcher), lx=str(lx), git=None, nvim_pilot=None),
    )
    result = run_doctor(config)
    assert result.exit_code == EXIT_ENVIRONMENT
    assert result.data is not None
    nvim = result.data["native_tools"]["nvim"]
    assert nvim["discoverable"] is True
    assert nvim["version_compatible"] is True
    assert nvim["isolated_ok"] is False
    assert nvim["isolated_startup"]["status"] == "failed"
    assert "NVIM_FORGE_NVIM" in (nvim["advice"] or "")
    assert any(d.code == "nvim_isolated_failed" for d in result.diagnostics)


def test_smoke_suite_marker_environment_and_runtime_only(tmp_path: Path) -> None:
    project = _minimal_project(tmp_path)
    (project / "tests").mkdir()

    (project / "tests" / "minimal_init.lua").write_text("return 1\n", encoding="utf-8")
    (project / "tests" / "smoke.lua").write_text("-- smoke\n", encoding="utf-8")
    test_dep = project / ".lux" / "5.1" / "test_dependencies" / "5.1" / "mini" / "src"
    test_dep.mkdir(parents=True)
    mode_file = tmp_path / "smoke-mode"
    nvim = _write_exec(
        tmp_path / "nvim",
        f"""
import os, pathlib, sys
mode = pathlib.Path({str(mode_file)!r}).read_text(encoding="utf-8").strip()
if "test_dependencies" in os.environ.get("LUA_PATH", ""):
    sys.stderr.write("test deps leaked\\n")
    sys.exit(1)
if mode == "ok":
    print("smoke: ok")
    sys.exit(0)
if mode == "empty":
    sys.exit(0)
if mode == "morph":
    sys.stderr.write("morph.nvim is required\\n")
    sys.exit(1)
sys.stderr.write("smoke failure: boom\\n")
sys.exit(1)
""",
    )
    base_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "home")}

    def config(mode: str) -> AppConfig:
        mode_file.write_text(mode, encoding="utf-8")
        return AppConfig(
            cwd=project,
            env=base_env,
            tools=ToolPaths(nvim=str(nvim), lx=None, git=None, nvim_pilot=None),
        )

    passed = run_test(config("ok"), suite="smoke")
    assert passed.exit_code == EXIT_OK
    assert passed.data is not None
    assert passed.data["schema"] == "nvim-forge.smoke/v1"
    assert passed.data["marker_seen"] is True
    empty = run_test(config("empty"), suite="smoke")
    assert empty.exit_code == EXIT_TEST
    assert any(d.code == "smoke_marker_missing" for d in empty.diagnostics)
    failed = run_test(config("fail"), suite="smoke")
    assert failed.exit_code == EXIT_TEST
    assert any(d.code == "smoke_failed" for d in failed.diagnostics)
    morph = run_test(config("morph"), suite="smoke")
    assert morph.exit_code == EXIT_ENVIRONMENT
    assert any("morph.nvim" in d.message for d in morph.diagnostics)


def test_mcp_static_resources_accept_extras_and_reject_missing_reference(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    for name in EXPECTED_SKILLS:
        directory = skills / name
        (directory / "references").mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            "# skill\n\nSee `references/guide.md`.\n", encoding="utf-8"
        )
        (directory / "references" / "guide.md").write_text("guide\n", encoding="utf-8")
    extra = skills / EXPECTED_SKILLS[0] / "references" / "extra.md"
    extra.write_text("extra\n", encoding="utf-8")
    ok = NvimPilotAdapter.static_check_skills_dir(skills)
    assert ok["complete"] is True
    (skills / EXPECTED_SKILLS[0] / "references" / "guide.md").unlink()
    missing = NvimPilotAdapter.static_check_skills_dir(skills)
    assert missing["complete"] is False
    assert any("guide.md" in item for item in missing["missing_resources"])


def _git(cwd: Path, git: str, *args: str) -> str:
    result = CommandRunner().run(
        [git, *args], cwd=cwd, env=minimal_env(dict(os.environ)), timeout=30
    )
    assert result.ok, result.stderr
    return result.stdout.strip()


def _tagged_repo(tmp_path: Path) -> tuple[Path, str, str]:
    git = shutil.which("git")
    if not git:
        pytest.skip("git executable not available")
    project = _minimal_project(tmp_path)
    lux_path = project / "lux.toml"
    lux_path.write_text(
        lux_path.read_text(encoding="utf-8").replace("OWNER", "acme"), encoding="utf-8"
    )
    (project / "lux.lock").write_text('{"version": "2.0.0"}\n', encoding="utf-8")
    (project / "README.md").write_text("# demo\n", encoding="utf-8")
    (project / ".gitignore").write_text("dist/\n", encoding="utf-8")
    _git(project, git, "init", "-q")
    _git(project, git, "add", "-A")
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "snapshot",
    )
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-a",
        "v0.1.0",
        "-m",
        "annotated",
    )
    commit = _git(project, git, "rev-parse", "HEAD")
    return project, git, commit


def test_release_source_snapshot_tag_move_symlink_and_determinism(tmp_path: Path) -> None:
    project, git, commit = _tagged_repo(tmp_path)
    env = minimal_env(dict(os.environ))
    source = resolve_release_source(env, git, project, "0.1.0")
    assert source.tag == "v0.1.0"
    assert source.commit == commit
    assert "lua/demo/init.lua" in source.files
    archive1 = build_commit_source_archive(source, epoch=1704067200)
    archive2 = build_commit_source_archive(source, epoch=1704067200)
    assert archive1 == archive2
    ignored = project / "lua" / "demo" / "extra.lua"
    ignored.write_text("return {}\n", encoding="utf-8")
    # Untracked file is ignored by the commit snapshot, while the dirty worktree
    # is rejected by strict source resolution.
    assert "lua/demo/extra.lua" not in source.files
    with pytest.raises(ReleaseSourceError) as excinfo:
        resolve_release_source(env, git, project, "0.1.0")
    assert excinfo.value.code == "release_worktree_dirty"
    ignored.unlink()
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-f",
        "v0.1.0",
        "HEAD",
    )
    (project / "note.txt").write_text("new\n", encoding="utf-8")
    _git(project, git, "add", "-A")
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "second",
    )
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-f",
        "v0.1.0",
        "HEAD",
    )
    with pytest.raises(ReleaseSourceError) as excinfo2:
        revalidate_release_source(env, git, project, source, "0.1.0")
    assert excinfo2.value.code == "release_source_changed"

    symlink_target = tmp_path / "outside.lua"
    symlink_target.write_text("return {}\n", encoding="utf-8")
    (project / "link.lua").symlink_to(symlink_target)
    _git(project, git, "add", "-A")
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "symlink",
    )
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-f",
        "v0.1.0",
        "HEAD",
    )
    with pytest.raises(ReleaseSourceError) as excinfo3:
        resolve_release_source(env, git, project, "0.1.0")
    assert excinfo3.value.code == "release_source_symlink"


def test_publish_readiness_requires_strict_manifest_and_rechecks_tag_and_lock(
    tmp_path: Path,
) -> None:
    project, git, commit = _tagged_repo(tmp_path)
    lock_sha = hashlib.sha256((project / "lux.lock").read_bytes()).hexdigest()
    dist = project / "dist"
    dist.mkdir()
    rockspec = b'rockspec_format = "3.1"\n'
    archive = b"archive-bytes"
    (dist / "demo-0.1.0-1.rockspec").write_bytes(rockspec)
    (dist / "demo-0.1.0.tar.gz").write_bytes(archive)
    artifacts = [
        {
            "name": "demo-0.1.0-1.rockspec",
            "version": "0.1.0",
            "sha256": hashlib.sha256(rockspec).hexdigest(),
            "size": len(rockspec),
            "purpose": "luarocks-rockspec",
            "path": "dist/demo-0.1.0-1.rockspec",
            "publishable": True,
        },
        {
            "name": "demo-0.1.0.tar.gz",
            "version": "0.1.0",
            "sha256": hashlib.sha256(archive).hexdigest(),
            "size": len(archive),
            "purpose": "source-archive",
            "path": "dist/demo-0.1.0.tar.gz",
            "publishable": True,
        },
    ]
    stages = [
        {"name": name, "status": "passed"}
        for name in (
            "prepare",
            "install",
            "startup",
            "first_use",
            "config",
            "feature",
            "health",
            "uninstall",
            "post_uninstall",
            "cleanup",
        )
    ]
    verification: dict[str, Any] = {
        "source": "git",
        "manager": "all",
        "commit": commit,
        "status": "passed",
        "managers": [
            {
                "manager": name,
                "status": "passed",
                "source": "git",
                "commit": commit,
                "manager_version": "1.0.0",
                "stages": stages,
                "cleanup": {"status": "passed"},
            }
            for name in ("lazy", "vim-plug")
        ],
    }
    manifest: dict[str, Any] = {
        "schema_version": "nvim-forge-artifacts/v1",
        "package": "demo",
        "version": "0.1.0",
        "artifacts": artifacts,
        "luarocks_publishable": True,
        "restrictions": [],
        "source_mode": "git",
        "source_tag": "v0.1.0",
        "source_commit": commit,
        "strict_release": True,
        "lock": {"path": "lux.lock", "sha256": lock_sha, "unchanged": True},
        "verification": verification,
        "stages": {
            name: "passed"
            for name in ("validate", "sync", "check", "smoke", "tests", "rockspec", "verify")
        },
    }
    (dist / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    env = minimal_env(dict(os.environ))
    config = AppConfig(
        cwd=project,
        env=env,
        tools=ToolPaths(nvim=None, lx=None, git=git, nvim_pilot=None),
    )
    ready = run_publish(config)
    assert ready.exit_code == EXIT_OK
    assert ready.data is not None
    assert ready.data["ready"] is True
    assert ready.data["blocking_reasons"] == []

    other_commit = _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit-tree",
        "HEAD^{tree}",
        "-p",
        "HEAD",
        "-m",
        "other commit",
    )
    _git(project, git, "tag", "-f", "v0.1.0", other_commit)
    moved = run_publish(config)
    assert moved.exit_code == EXIT_OK
    assert moved.data is not None
    assert moved.data["ready"] is False
    assert any("release tag v0.1.0" in reason for reason in moved.data["blocking_reasons"])
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-f",
        "v0.1.0",
        "HEAD",
    )
    (project / "lux.lock").write_text('{"version": "2.0.0", "changed": true}\n', encoding="utf-8")
    drift = run_publish(config)
    assert drift.data is not None
    assert drift.data["ready"] is False
    assert any("lux.lock sha256 mismatch" in reason for reason in drift.data["blocking_reasons"])

    (project / "lux.lock").write_text((project / "lux.lock").read_text(encoding="utf-8"))
    (dist / "demo-0.1.0.tar.gz").write_bytes(b"tampered")
    tampered = run_publish(config)
    assert tampered.exit_code != EXIT_OK
    assert any(d.code == "artifacts_invalid" for d in tampered.diagnostics)


def test_strict_release_build_uses_snapshot_and_records_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = shutil.which("git")
    if not git:
        pytest.skip("git executable not available")
    project = tmp_path / "demo.nvim"
    project.mkdir()
    names = normalize_names("demo.nvim")
    rendered = render_project(load_template("basic"), names)
    for item in rendered.files:
        dest = project / item.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(item.content, encoding="utf-8")
    (project / "lux.lock").write_text('{"version": "2.0.0"}\n', encoding="utf-8")
    _git(project, git, "init", "-q")
    _git(project, git, "add", "-A")
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "snapshot",
    )
    _git(
        project,
        git,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "tag",
        "-a",
        "v0.1.0",
        "-m",
        "annotated",
    )
    commit = _git(project, git, "rev-parse", "HEAD")
    lock_before = (project / "lux.lock").read_bytes()

    def fake_sync(config: AppConfig, **kwargs: Any) -> Result[dict[str, Any]]:
        return Result(data={"lua_version": "5.1"}, message="sync ok")

    def fake_check(config: AppConfig) -> Result[dict[str, Any]]:
        return Result(data={"counts": {"passed": 1, "failed": 0, "skipped": 0}}, message="ok")

    def fake_test(
        config: AppConfig, *, suite: str = "all", **kwargs: Any
    ) -> Result[dict[str, Any]]:
        if suite == "smoke":
            return Result(
                data={"schema": "nvim-forge.smoke/v1", "state": "passed"},
                message="smoke ok",
            )
        return Result(
            data={"counts": {"passed": 11, "failed": 0, "skipped": 0, "total": 11}},
            message="tests ok",
        )

    def fake_verify(config: AppConfig, **kwargs: Any) -> Result[dict[str, Any]]:
        stages = [
            {"name": name, "status": "passed"}
            for name in (
                "prepare",
                "install",
                "startup",
                "first_use",
                "config",
                "feature",
                "health",
                "uninstall",
                "post_uninstall",
                "cleanup",
            )
        ]
        return Result(
            data={
                "status": "passed",
                "source": "git",
                "manager": "all",
                "commit": commit,
                "managers": [
                    {
                        "manager": name,
                        "status": "passed",
                        "source": "git",
                        "commit": commit,
                        "manager_version": "1.0.0",
                        "stages": stages,
                        "cleanup": {"status": "passed"},
                    }
                    for name in ("lazy", "vim-plug")
                ],
            },
            message="verify ok",
        )

    def fake_generate(self: Any) -> bytes:
        self.tag = self.release_source.tag
        self.commit_sha = self.release_source.commit
        self.stage("source_tag", "passed", tag=self.tag, commit=self.commit_sha)
        self.stage("rockspec", "passed", file="demo-0.1.0-1.rockspec")
        return (
            b'rockspec_format = "3.1"\npackage = "demo"\nversion = "0.1.0-1"\n'
            b'source = { url = "https://example.invalid/tags/v0.1.0.tar.gz", tag = "v0.1.0" }\n'
            b'build = { type = "builtin", modules = { demo = "lua/demo/init.lua" } }\n'
            b"dependencies = {}\n"
        )

    monkeypatch.setattr(build_mod, "sync_project", fake_sync)
    monkeypatch.setattr(build_mod, "run_check", fake_check)
    monkeypatch.setattr(build_mod, "run_test", fake_test)
    monkeypatch.setattr(build_mod, "run_verify", fake_verify)
    monkeypatch.setattr(build_mod._BuildRun, "generate_rockspec", fake_generate)
    env = minimal_env(dict(os.environ))
    config = AppConfig(
        cwd=project,
        env=env,
        tools=ToolPaths(nvim=shutil.which("nvim"), lx=None, git=git, nvim_pilot=None),
    )
    result = build_mod.run_build(config, release=True)
    assert result.exit_code == EXIT_OK, result.message
    assert result.data is not None
    stages = {stage["name"]: stage["status"] for stage in result.data["stages"]}
    assert {"validate", "sync", "check", "smoke", "tests", "source_tag", "rockspec"} <= set(stages)
    assert stages["source_tag"] == "passed"
    assert stages["verify"] == "passed"
    manifest = json.loads((project / "dist" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["strict_release"] is True
    assert manifest["source_mode"] == "git"
    assert manifest["source_tag"] == "v0.1.0"
    assert manifest["source_commit"] == commit
    assert manifest["verification"]["status"] == "passed"
    assert {item["manager"] for item in manifest["verification"]["managers"]} == {
        "lazy",
        "vim-plug",
    }
    assert (project / "lux.lock").read_bytes() == lock_before
    assert not (project / "demo-0.1.0-1.rockspec").exists()
