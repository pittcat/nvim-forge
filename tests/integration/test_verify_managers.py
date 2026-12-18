"""Real plugin-manager install, cold-start and uninstall verification tests."""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path

import pytest

from nvim_forge.scaffolding.naming import normalize_names
from tests.support.git_http import GitHttpServer
from tests.support.verify_helpers import (
    bare_repo_from_project,
    commit_all,
    generate_project,
    git_head,
    make_consumer_bin,
    make_tls_cert,
    make_user_home,
    manager_args,
    manager_map,
    parse_single_json,
    require_tool,
    resolve_real_nvim,
    run_native,
    stage_map,
    tree_hashes,
    verify_temp_roots,
)

pytestmark = pytest.mark.real_tools

DEAD_PROXY = "http://127.0.0.1:9"


def _dead_proxy_env() -> dict[str, str]:
    env = {
        "HTTP_PROXY": DEAD_PROXY,
        "HTTPS_PROXY": DEAD_PROXY,
        "ALL_PROXY": DEAD_PROXY,
        "http_proxy": DEAD_PROXY,
        "https_proxy": DEAD_PROXY,
        "all_proxy": DEAD_PROXY,
        "NO_PROXY": "",
        "no_proxy": "",
    }
    return env


def _context(tmp_path: Path) -> dict[str, Path]:
    nvim = resolve_real_nvim()
    git = require_tool("git")
    return {
        "nvim": Path(nvim),
        "git": Path(git),
        "bin_dir": make_consumer_bin(tmp_path, nvim, git),
        "home": make_user_home(tmp_path),
        "tmpdir": tmp_path / "verify-tmp",
    }


def _run(
    project: Path,
    ctx: dict[str, Path],
    assets: dict[str, Path],
    *,
    source: str,
    manager: str = "all",
    extra_args: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
):
    args = [*manager_args(assets, manager=manager), "--source", source]
    if extra_args:
        args += extra_args
    args.append("--json")
    return run_native(
        project,
        args,
        nvim=str(ctx["nvim"]),
        bin_dir=ctx["bin_dir"],
        home=ctx["home"],
        tmpdir=ctx["tmpdir"],
        extra_env=extra_env,
    )


def _failed_stage_names(manager: dict) -> set[str]:
    return {stage["name"] for stage in manager["stages"] if stage["status"] == "failed"}


def _clear_locked_temp(tmpdir: Path) -> None:
    if not tmpdir.exists():
        return
    for root, dirs, files in os.walk(tmpdir):
        for name in dirs:
            with contextlib.suppress(OSError):
                os.chmod(Path(root) / name, 0o700)
        for name in files:
            with contextlib.suppress(OSError):
                os.chmod(Path(root) / name, 0o600)
    shutil.rmtree(tmpdir, ignore_errors=True)


def test_git_install_both_managers_verify_commit_and_uninstall(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "git-verify.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
        commit=True,
    )
    sha = git_head(project, str(ctx["git"]))
    before = tree_hashes(project)

    proc = _run(project, ctx, verify_assets, source="git")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    assert report["status"] == "passed"
    assert report["source"] == "git"
    managers = manager_map(report)
    assert set(managers) == {"lazy", "vim-plug"}
    for name, manager in managers.items():
        assert manager["status"] == "passed", (name, manager)
        assert manager["commit"] == sha
        stages = stage_map(manager)
        assert stages["install"]["status"] == "passed"
        assert stages["install"]["details"]["actual_commit"] == sha
        assert stages["install"]["details"]["managed_root_independent"] is True
        assert stages["uninstall"]["status"] == "passed"
        assert stages["uninstall"]["details"]["mode"] == "manager_clean"
        assert stages["uninstall"]["details"]["managed_dir_removed"] is True
        assert stages["post_uninstall"]["status"] == "passed"
        assert stage_map(manager)["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["managed_dir_removed"] is True
    assert report["cleanup"]["status"] == "passed"
    assert report["cleanup"]["managed_dir_removed"] is True
    assert report["cleanup"]["temp_root_removed"] is True
    assert tree_hashes(project) == before
    assert verify_temp_roots(ctx["tmpdir"]) == []


@pytest.mark.parametrize(
    ("removed_rel", "expected_stage", "expected_code"),
    [
        ("lua/{namespace}/init.lua", "install", "missing_module"),
        ("plugin/{namespace}.lua", "install", "missing_entry"),
        ("scripts/verify/feature.lua", "first_use", "feature_script_missing"),
    ],
)
def test_git_install_rejects_missing_committed_files(
    tmp_path: Path,
    verify_assets: dict[str, Path],
    removed_rel: str,
    expected_stage: str,
    expected_code: str,
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "missing-file.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("missing-file.nvim")
    target = project / removed_rel.format(namespace=names.namespace)
    target.unlink()
    commit_all(project, str(ctx["git"]))

    proc = _run(project, ctx, verify_assets, source="git")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    assert report["status"] == "failed"
    managers = manager_map(report)
    for name, manager in managers.items():
        assert manager["status"] == "failed", name
        stages = stage_map(manager)
        assert stages[expected_stage]["status"] == "failed", (name, stages[expected_stage])
        assert stages[expected_stage]["reason"]
        codes = {item["code"] for item in manager["diagnostics"]}
        assert expected_code in codes, (name, codes)
        assert stages["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["status"] == "passed"
    assert verify_temp_roots(ctx["tmpdir"]) == []


def test_git_install_reports_broken_entry_after_proxy_command(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "broken-entry.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("broken-entry.nvim")
    init_path = project / "lua" / names.namespace / "init.lua"
    original = init_path.read_text(encoding="utf-8")
    init_path.write_text('error("intentional broken entry")\n' + original, encoding="utf-8")
    commit_all(project, str(ctx["git"]))

    proc = _run(project, ctx, verify_assets, source="git")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    managers = manager_map(report)
    for name, manager in managers.items():
        assert manager["status"] == "failed", name
        stages = stage_map(manager)
        failed = [
            stage
            for stage in stages.values()
            if stage["status"] == "failed" and str(stage["reason"]).strip()
        ]
        assert failed, (name, stages)
        if name == "lazy":
            assert stages["startup"]["status"] == "passed"
            assert stages["startup"]["details"]["command_exists"] is True
            assert stages["first_use"]["status"] == "failed"
            assert "broken" in str(stages["first_use"]["reason"])
        else:
            assert stages["startup"]["status"] == "failed"
            assert "intentional broken entry" in str(stages["startup"]["reason"])
        assert stages["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["status"] == "passed"
    assert verify_temp_roots(ctx["tmpdir"]) == []


def test_remote_https_install_verifies_head_and_rejects_wrong_commit(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "remote-verify.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
        commit=True,
    )
    sha = git_head(project, str(ctx["git"]))
    mirror_root = tmp_path / "mirror-root"
    bare_repo_from_project(project, str(ctx["git"]), mirror_root)
    cert, key = make_tls_cert(tmp_path)
    with GitHttpServer(mirror_root, certfile=cert, keyfile=key) as server:
        repo_url = f"{server.base_url}/project.git"
        trusted_env = {
            "GIT_SSL_CAINFO": str(cert),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
        proc = _run(
            project,
            ctx,
            verify_assets,
            source="remote",
            extra_args=["--repo", repo_url, "--commit", sha],
            extra_env=trusted_env,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        report = parse_single_json(proc.stdout)
        assert report["status"] == "passed"
        for name, manager in manager_map(report).items():
            assert manager["status"] == "passed", (name, manager)
            assert manager["commit"] == sha
            assert manager["expected_commit"] == sha
            assert stage_map(manager)["install"]["details"]["actual_commit"] == sha
            assert manager["cleanup"]["status"] == "passed"
        assert verify_temp_roots(ctx["tmpdir"]) == []

        wrong = "0" * 40
        bad = _run(
            project,
            ctx,
            verify_assets,
            source="remote",
            extra_args=["--repo", repo_url, "--commit", wrong],
            extra_env=trusted_env,
        )
        assert bad.returncode == 4, bad.stdout + bad.stderr
        bad_report = parse_single_json(bad.stdout)
        assert bad_report["status"] == "failed"
        for name, manager in manager_map(bad_report).items():
            assert manager["status"] == "failed", name
            assert manager["expected_commit"] == wrong
            assert stage_map(manager)["install"]["status"] == "failed"
            assert stage_map(manager)["cleanup"]["status"] == "passed"
            assert manager["cleanup"]["status"] == "passed"
        assert verify_temp_roots(ctx["tmpdir"]) == []


def test_git_source_and_offline_manager_install_work_with_dead_proxy(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "offline-verify.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
        commit=True,
    )
    proc = _run(
        project,
        ctx,
        verify_assets,
        source="git",
        extra_env=_dead_proxy_env(),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    assert report["status"] == "passed"
    assert all(item["status"] == "passed" for item in report["managers"])
    assert verify_temp_roots(ctx["tmpdir"]) == []

    # Remote clone must fail cleanly under the dead proxy and must not fall back.
    dead_remote = _run(
        project,
        ctx,
        verify_assets,
        source="remote",
        extra_args=[
            "--repo",
            "https://github.com/jrop/morph.nvim.git",
            "--commit",
            "3d3d5ca1dfa52f3bad8cb90c18eb1c2c6baca6ba",
        ],
        extra_env=_dead_proxy_env(),
    )
    assert dead_remote.returncode == 4, dead_remote.stdout + dead_remote.stderr
    dead_report = parse_single_json(dead_remote.stdout)
    assert dead_report["status"] == "failed"
    for name, manager in manager_map(dead_report).items():
        assert manager["status"] == "failed", name
        stages = stage_map(manager)
        assert stages["install"]["status"] == "failed"
        assert stages["first_use"]["status"] == "skipped"
        assert stages["cleanup"]["status"] == "passed"
    assert verify_temp_roots(ctx["tmpdir"]) == []


def test_timeout_kills_feature_process_and_still_cleans_up(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "timeout-verify.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("timeout-verify.nvim")
    init_path = project / "lua" / names.namespace / "init.lua"
    content = init_path.read_text(encoding="utf-8")
    content = content.replace(
        "function M.show()",
        "function M.show()\n  vim.wait(10000, function()\n    return false\n  end)",
        1,
    )
    init_path.write_text(content, encoding="utf-8")
    commit_all(project, str(ctx["git"]))

    proc = _run(
        project,
        ctx,
        verify_assets,
        source="git",
        extra_args=["--timeout", "3"],
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    assert report["status"] == "failed"
    for name, manager in manager_map(report).items():
        assert manager["status"] == "failed", name
        stages = stage_map(manager)
        assert stages["first_use"]["status"] == "failed", (name, stages["first_use"])
        assert "timed out" in str(stages["first_use"]["reason"]).lower()
        codes = {item["code"] for item in manager["diagnostics"]}
        assert "process_timeout" in codes, (name, codes)
        assert stages["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["status"] == "passed"
        assert manager["cleanup"]["temp_root_removed"] is True
    assert verify_temp_roots(ctx["tmpdir"]) == []


def test_cleanup_failure_is_reported_separately_and_cleaned_by_test(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "cleanup-fail.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("cleanup-fail.nvim")
    init_path = project / "lua" / names.namespace / "init.lua"
    content = init_path.read_text(encoding="utf-8")
    lock_code = (
        "function M.show()\n"
        '  local locked = vim.fs.joinpath(vim.env.TMPDIR or "/tmp", "locked-dir")\n'
        '  vim.fn.mkdir(locked, "p")\n'
        '  local handle = io.open(locked .. "/file.txt", "w")\n'
        '  if handle then handle:write("locked"); handle:close() end\n'
        "  local uv = vim.uv or vim.loop\n"
        "  uv.fs_chmod(locked, 320)"
    )
    content = content.replace("function M.show()", lock_code, 1)
    init_path.write_text(content, encoding="utf-8")
    try:
        proc = _run(project, ctx, verify_assets, source="local", manager="lazy")
        assert proc.returncode == 4, proc.stdout + proc.stderr
        report = parse_single_json(proc.stdout)
        assert report["status"] == "failed"
        lazy = manager_map(report)["lazy"]
        assert lazy["status"] == "failed"
        stages = stage_map(lazy)
        assert stages["first_use"]["status"] == "passed"
        assert stages["cleanup"]["status"] == "failed"
        assert lazy["cleanup"]["status"] == "failed"
        assert lazy["cleanup"]["temp_root_removed"] is False
        assert lazy["cleanup"]["residual"]
        codes = {item["code"] for item in lazy["diagnostics"]}
        assert "cleanup_failed" in codes
        assert report["cleanup"]["status"] == "failed"
        assert verify_temp_roots(ctx["tmpdir"]), "expected residual isolated root"
    finally:
        _clear_locked_temp(ctx["tmpdir"])
    assert verify_temp_roots(ctx["tmpdir"]) == []


def test_symlink_module_escape_is_rejected(tmp_path: Path, verify_assets: dict[str, Path]) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "symlink-escape.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("symlink-escape.nvim")
    outside = tmp_path / "outside.lua"
    outside.write_text("return { setup = function() end }\n", encoding="utf-8")
    init_path = project / "lua" / names.namespace / "init.lua"
    init_path.unlink()
    init_path.symlink_to(outside)

    proc = _run(project, ctx, verify_assets, source="local")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    for name, manager in manager_map(report).items():
        stages = stage_map(manager)
        assert stages["install"]["status"] == "failed", (name, stages["install"])
        assert "symlink" in str(stages["install"]["reason"]).lower()
        codes = {item["code"] for item in manager["diagnostics"]}
        assert "path_escape" in codes, (name, codes)
        assert stages["cleanup"]["status"] == "passed"
    assert outside.read_text(encoding="utf-8") == "return { setup = function() end }\n"


def test_same_name_global_plugin_in_inherited_home_is_isolated(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "shadow-safe.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    names = normalize_names("shadow-safe.nvim")
    decoy_root = (
        ctx["home"]
        / ".local"
        / "share"
        / "nvim"
        / "site"
        / "pack"
        / "global"
        / "start"
        / "decoy.nvim"
    )
    decoy = decoy_root / "lua" / names.namespace / "init.lua"
    decoy.parent.mkdir(parents=True)
    decoy.write_text('error("decoy global plugin must not be loaded")\n', encoding="utf-8")
    (ctx["home"] / ".config" / "nvim" / "init.lua").write_text(
        f"vim.opt.runtimepath:prepend({str(decoy_root)!r})\n", encoding="utf-8"
    )
    decoy_before = decoy.read_text(encoding="utf-8")

    proc = _run(project, ctx, verify_assets, source="local")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = parse_single_json(proc.stdout)
    assert report["status"] == "passed"
    for name, manager in manager_map(report).items():
        stages = stage_map(manager)
        assert stages["startup"]["status"] == "passed", name
        assert stages["first_use"]["status"] == "passed", name
        assert stages["config"]["details"]["module_source"].startswith(str(project.resolve()))
    assert decoy.read_text(encoding="utf-8") == decoy_before


def test_consecutive_verification_runs_are_independent(
    tmp_path: Path, verify_assets: dict[str, Path]
) -> None:
    ctx = _context(tmp_path)
    project = generate_project(
        tmp_path / "projects",
        "basic",
        "repeat-verify.nvim",
        nvim=str(ctx["nvim"]),
        git=str(ctx["git"]),
    )
    reports = []
    for _ in range(2):
        proc = _run(project, ctx, verify_assets, source="local")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        reports.append(parse_single_json(proc.stdout))
        assert verify_temp_roots(ctx["tmpdir"]) == []
    for report in reports:
        assert report["status"] == "passed"
        for manager in report["managers"]:
            stages = stage_map(manager)
            assert all(
                stages[name]["status"] == "passed"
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
            )
    first_managers = manager_map(reports[0])
    second_managers = manager_map(reports[1])
    for name in ("lazy", "vim-plug"):
        assert first_managers[name]["manager_version"] == second_managers[name]["manager_version"]
        assert list(stage_map(first_managers[name])) == list(stage_map(second_managers[name]))
