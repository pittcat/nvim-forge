"""Build workflow (Phase 04: local validation; Phase 07 adds packaging)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from nvim_forge.adapters import NeovimAdapter, minimal_env
from nvim_forge.config import AppConfig
from nvim_forge.errors import EXIT_ERROR, EXIT_OK, UsageError
from nvim_forge.result import Result
from nvim_forge.workflows.isolated_env import find_project_root


def _project_root(config: AppConfig) -> Path:
    try:
        return find_project_root(config.cwd)
    except ValueError as exc:
        raise UsageError(str(exc), hint="Run this command from the plugin project root.") from exc


def run_build(config: AppConfig) -> Result[dict[str, Any]]:
    """Validate project readiness locally. Artifact packaging arrives in Phase 07."""
    root = _project_root(config)
    problems: list[str] = []
    lux_path = root / "lux.toml"
    manifest: dict[str, Any] = {}
    if not lux_path.is_file():
        problems.append("lux.toml is missing")
    else:
        try:
            manifest = tomllib.loads(lux_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            problems.append(f"lux.toml is invalid: {exc}")
    lock_path = root / "lux.lock"
    if not lock_path.is_file():
        problems.append("lux.lock is missing (run `lx sync --lua-version 5.1`)")
    else:
        try:
            lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
            if not isinstance(lock_data, dict) or "version" not in lock_data:
                problems.append("lux.lock is invalid")
        except json.JSONDecodeError as exc:
            problems.append(f"lux.lock is invalid JSON: {exc}")
    lua_files = sorted((root / "lua").rglob("*.lua")) if (root / "lua").is_dir() else []
    if not lua_files:
        problems.append("no lua/**/*.lua files found")
    if not config.tools.nvim:
        problems.append("nvim is required for syntax validation")
    else:
        adapter = NeovimAdapter(config.tools.nvim, env=minimal_env(config.env))
        if adapter.is_available() and lua_files:
            syntax = adapter.check_lua_syntax(lua_files, env=minimal_env(config.env))
            if not syntax.ok:
                problems.append(f"Lua syntax validation failed: {syntax.summary()}")
        elif not adapter.is_available():
            problems.append("nvim executable not found")
    if problems:
        result = Result(
            data={
                "stage": "validation",
                "project_root": str(root),
                "manifest": {
                    "package": manifest.get("package"),
                    "version": manifest.get("version"),
                },
                "problems": problems,
                "artifacts": [],
            },
            exit_code=EXIT_ERROR,
        )
        for problem in problems:
            result.add_diagnostic("error", "build_validation", problem)
        result.message = "build: validation failed: " + "; ".join(problems)
        return result
    return Result(
        data={
            "stage": "validation",
            "project_root": str(root),
            "manifest": {
                "package": manifest.get("package"),
                "version": manifest.get("version"),
            },
            "lua_files": len(lua_files),
            "problems": [],
            "artifacts": [],
            "note": (
                "Phase 04 performs local validation only; final packaging "
                "is implemented in Phase 07."
            ),
        },
        exit_code=EXIT_OK,
        message=(
            f"build: local validation passed for {manifest.get('package')} "
            f"(packaging artifacts are produced by Phase 07 workflow)"
        ),
    )
