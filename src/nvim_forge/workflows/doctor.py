"""Doctor workflow: read-only diagnosis of native tools, MCP and project setup."""

from __future__ import annotations

import json
import platform
import shutil
import tomllib
from pathlib import Path
from typing import Any

from nvim_forge.adapters import (
    CommandRunner,
    GitAdapter,
    LuxAdapter,
    NeovimAdapter,
    NvimPilotAdapter,
    minimal_env,
)
from nvim_forge.config import AppConfig
from nvim_forge.errors import EXIT_ENVIRONMENT, EXIT_OK
from nvim_forge.result import DiagnosticLevel, Result

OPTIONAL_TOOLS: tuple[tuple[str, str, str], ...] = (
    ("stylua", "NVIM_FORGE_STYLUA", "Formatter used by `nvim-forge fmt` and `lx fmt`."),
    ("selene", "NVIM_FORGE_SELENE", "Static linter for Lua."),
    ("lua-language-server", "NVIM_FORGE_LUALS", "LuaLS language server for editor diagnostics."),
    ("emmylua_ls", "NVIM_FORGE_EMMYLUA", "EmmyLua language server (alternative to LuaLS)."),
)


def _resolve_tool(
    name: str,
    env_var: str,
    *,
    config: AppConfig,
    explicit: str | None = None,
) -> str | None:
    if explicit:
        return explicit
    override = config.env.get(env_var)
    if override:
        return override
    return shutil.which(name, path=config.env.get("PATH", ""))


def _probe_optional_tool(
    name: str,
    env_var: str,
    advice: str,
    *,
    config: AppConfig,
    runner: CommandRunner,
    probe_env: dict[str, str],
) -> dict[str, Any]:
    resolved = _resolve_tool(name, env_var, config=config)
    if not resolved:
        return {
            "name": name,
            "required": False,
            "status": "missing",
            "path": None,
            "version": None,
            "advice": advice,
        }
    result = runner.run([resolved, "--version"], env=probe_env, timeout=15)
    text = (result.stdout or result.stderr).strip().splitlines()
    version = text[0].strip() if text else None
    return {
        "name": name,
        "required": False,
        "status": "ok" if result.ok else "error",
        "path": resolved,
        "version": version,
        "advice": None if result.ok else result.summary(),
        "returncode": result.returncode,
    }


def _project_client_configs(root: Path) -> dict[str, Any]:
    claude_path = root / ".mcp.json"
    codex_path = root / ".codex" / "config.toml"
    claude: dict[str, Any] = {"path": ".mcp.json", "status": "missing", "server": None}
    if claude_path.is_file():
        try:
            data = json.loads(claude_path.read_text(encoding="utf-8"))
            servers = data.get("mcpServers") if isinstance(data, dict) else None
            server = servers.get("nvim") if isinstance(servers, dict) else None
            if isinstance(server, dict) and server.get("command") == "nvim-pilot":
                claude = {
                    "path": ".mcp.json",
                    "status": "ok",
                    "server": {
                        "command": server.get("command"),
                        "args": server.get("args", []),
                    },
                }
            else:
                claude = {
                    "path": ".mcp.json",
                    "status": "invalid",
                    "server": None,
                    "detail": "mcpServers.nvim.command must be 'nvim-pilot'",
                }
        except (OSError, json.JSONDecodeError) as exc:
            claude = {
                "path": ".mcp.json",
                "status": "invalid",
                "server": None,
                "detail": f"cannot parse JSON: {exc}",
            }

    codex: dict[str, Any] = {"path": ".codex/config.toml", "status": "missing", "server": None}
    if codex_path.is_file():
        try:
            data = tomllib.loads(codex_path.read_text(encoding="utf-8"))
            servers = data.get("mcp_servers")
            server = servers.get("nvim") if isinstance(servers, dict) else None
            if isinstance(server, dict) and server.get("command") == "nvim-pilot":
                codex = {
                    "path": ".codex/config.toml",
                    "status": "ok",
                    "server": {
                        "command": server.get("command"),
                        "args": server.get("args", []),
                    },
                }
            else:
                codex = {
                    "path": ".codex/config.toml",
                    "status": "invalid",
                    "server": None,
                    "detail": "mcp_servers.nvim.command must be 'nvim-pilot'",
                }
        except (OSError, tomllib.TOMLDecodeError) as exc:
            codex = {
                "path": ".codex/config.toml",
                "status": "invalid",
                "server": None,
                "detail": f"cannot parse TOML: {exc}",
            }
    return {"claude_code": claude, "codex": codex}


def _inspect_skills_dir(
    root: Path,
    relative: str,
    adapter: NvimPilotAdapter,
    nvim_pilot_skills_supported: bool,
) -> dict[str, Any]:
    directory = root / relative
    if not directory.is_dir():
        return {"path": relative, "status": "missing", "complete": False, "method": "none"}
    static = NvimPilotAdapter.static_check_skills_dir(directory)
    if nvim_pilot_skills_supported:
        plan = adapter.inspect_skills_dir(directory)
        if plan.conflicts:
            status = "conflict"
        elif plan.creates or not static["complete"]:
            status = "incomplete"
        elif plan.complete:
            status = "complete"
        else:
            status = "error"
        return {
            "path": relative,
            "status": status,
            "complete": status == "complete",
            "method": "nvim-pilot-dry-run",
            "missing_files": list(plan.creates),
            "conflicts": list(plan.conflicts),
            "missing_resources": static["missing_resources"],
        }
    return {
        "path": relative,
        "status": "complete" if static["complete"] else "incomplete",
        "complete": static["complete"],
        "method": "static",
        "missing_skills": static["missing_skills"],
        "missing_skill_md": static["missing_skill_md"],
        "missing_resources": static["missing_resources"],
    }


def _project_section(
    root: Path,
    adapter: NvimPilotAdapter,
    nvim_pilot_skills_supported: bool,
) -> dict[str, Any]:
    detected = (
        (root / "lux.toml").is_file()
        or (root / ".agents" / "rules").is_dir()
        or (root / "lua").is_dir()
        or (root / ".mcp.json").is_file()
    )
    section: dict[str, Any] = {
        "root": str(root),
        "detected": detected,
        "client_configs": None,
        "skills": None,
        "trust": (
            "Client trust/approval must be confirmed inside each client; a static "
            "config check cannot prove the MCP server is connected or tools callable."
        ),
    }
    if not detected:
        return section
    section["client_configs"] = _project_client_configs(root)
    section["skills"] = {
        "agents": _inspect_skills_dir(root, ".agents/skills", adapter, nvim_pilot_skills_supported),
        "claude_code": _inspect_skills_dir(
            root, ".claude/skills", adapter, nvim_pilot_skills_supported
        ),
    }
    return section


def run_doctor(config: AppConfig) -> Result[dict[str, Any]]:
    """Collect tool and project diagnostics without writing any user configuration."""
    runner = CommandRunner()
    probe_env = minimal_env(config.env)
    report_diagnostics = Result[dict[str, Any]]()

    def diag(level: DiagnosticLevel, code: str, message: str) -> None:
        report_diagnostics.add_diagnostic(level, code, message)

    # --- Required native toolchain ---
    nvim_adapter = NeovimAdapter(config.tools.nvim, runner=runner, env=probe_env)
    nvim_info: dict[str, Any]
    if not nvim_adapter.is_available():
        nvim_info = {
            "name": "nvim",
            "required": True,
            "status": "missing",
            "path": None,
            "version": None,
            "compatible": False,
            "discoverable": False,
            "version_compatible": False,
            "isolated_ok": False,
            "isolated_startup": {
                "status": "skipped",
                "ok": False,
                "returncode": None,
                "reason": "nvim executable was not found",
            },
            "advice": "Install Neovim >= 0.10 and ensure `nvim` is on PATH or set NVIM_FORGE_NVIM.",
        }
        diag("error", "nvim_missing", nvim_info["advice"])
    else:
        probe = nvim_adapter.probe(env=probe_env)
        resolved = runner.resolve(config.tools.nvim or "nvim", env=probe_env)
        compatible = probe.compatible and probe.version_tuple is not None
        isolated_result = nvim_adapter.probe_isolated(base_env=config.env)
        isolated_reason: str | None = None
        if not isolated_result.ok:
            detail = (isolated_result.stderr or isolated_result.stdout).strip()
            isolated_reason = detail[:500] if detail else isolated_result.summary()
        isolated_info = {
            "status": "ok" if isolated_result.ok else "failed",
            "ok": isolated_result.ok,
            "returncode": isolated_result.returncode,
            "reason": isolated_reason,
        }
        status = (
            "ok"
            if compatible and isolated_result.ok
            else ("incompatible" if not compatible else "isolated_failed")
        )
        advice: str | None
        if not compatible:
            advice = (
                "; ".join(probe.issues)
                or "Use Neovim >= 0.10 with LuaJIT for Neovim plugin development."
            )
        elif not isolated_result.ok:
            advice = (
                "nvim starts with your real HOME but failed in an isolated HOME/XDG sandbox; "
                "set NVIM_FORGE_NVIM to the real Neovim binary instead of a launcher shim "
                f"(reason: {isolated_reason})"
            )
        else:
            advice = None
        nvim_info = {
            "name": "nvim",
            "required": True,
            "status": status,
            "path": resolved,
            "discoverable": True,
            "version_compatible": compatible,
            "isolated_ok": isolated_result.ok,
            "isolated_startup": isolated_info,
            **probe.to_dict(),
            "advice": advice,
        }
        if not compatible:
            diag("error", "nvim_incompatible", f"nvim incompatible: {nvim_info['advice']}")
        elif not isolated_result.ok:
            diag(
                "error",
                "nvim_isolated_failed",
                f"nvim failed isolated startup: {isolated_reason or isolated_result.summary()}",
            )

    lx_adapter = LuxAdapter(config.tools.lx, runner=runner, env=probe_env)
    lx_info: dict[str, Any]
    if not lx_adapter.is_available():
        lx_info = {
            "name": "lx",
            "required": True,
            "status": "missing",
            "path": None,
            "version": None,
            "compatible": False,
            "advice": (
                "Install Lux (lx >= 0.55.10) and ensure `lx` is on PATH or set NVIM_FORGE_LX."
            ),
        }
        diag("error", "lx_missing", lx_info["advice"])
    else:
        lx_version = lx_adapter.version()
        compatible, reason = lx_adapter.compatibility()
        lx_info = {
            "name": "lx",
            "required": True,
            "status": "ok" if compatible else "incompatible",
            "path": runner.resolve(config.tools.lx or "lx", env=probe_env),
            "version": lx_version,
            "compatible": compatible,
            "advice": None if compatible else (reason or "Upgrade Lux to >= 0.55.10."),
        }
        if not compatible:
            diag("error", "lx_incompatible", f"lx incompatible: {lx_info['advice']}")

    git_adapter = GitAdapter(config.tools.git, runner=runner, env=probe_env)
    git_info: dict[str, Any]
    if not git_adapter.is_available():
        git_info = {
            "name": "git",
            "required": False,
            "conditional_required": True,
            "status": "missing",
            "path": None,
            "version": None,
            "advice": "Git is required when fetching dependencies or initializing repositories.",
        }
        diag("warning", "git_missing", git_info["advice"])
    else:
        git_info = {
            "name": "git",
            "required": False,
            "conditional_required": True,
            "status": "ok",
            "path": runner.resolve(config.tools.git or "git", env=probe_env),
            "version": git_adapter.version(),
            "advice": None,
        }

    # --- Optional formatting/lint/LSP tools ---
    optional_tools: dict[str, Any] = {}
    for name, env_var, advice in OPTIONAL_TOOLS:
        info = _probe_optional_tool(
            name, env_var, advice, config=config, runner=runner, probe_env=probe_env
        )
        optional_tools[name] = info
        if info["status"] == "missing":
            diag("warning", f"{name}_missing", f"optional tool missing: {name} ({advice})")

    # --- nvim-pilot section (does not fail plain doctor when absent) ---
    mcp_adapter = NvimPilotAdapter(config.tools.nvim_pilot, env=probe_env, runner=runner)
    mcp_info: dict[str, Any]
    skills_supported = False
    if not mcp_adapter.is_available():
        mcp_info = {
            "name": "nvim-pilot",
            "required": False,
            "status": "missing",
            "available": False,
            "path": None,
            "version": None,
            "skills_subcommand": False,
            "skills": [],
            "advice": (
                "Install nvim-pilot >= 0.8.0 for automatic project client config and skills. "
                "Plain native checks work without it; new/init require it unless --no-mcp."
            ),
        }
        diag("warning", "nvim_pilot_missing", mcp_info["advice"])
    else:
        compatible, reason = mcp_adapter.compatibility()
        supported, support_error = mcp_adapter.skills_supported()
        skills_supported = supported
        entries: list[dict[str, str]] = []
        if supported:
            _ok, listed, _err = mcp_adapter.skills_list()
            entries = [entry.to_dict() for entry in listed]
        status = "ok" if compatible and supported else "incompatible"
        advice = None
        if not compatible:
            advice = reason or "Upgrade nvim-pilot."
        elif not supported:
            advice = support_error or "nvim-pilot skills subcommand is unavailable."
        mcp_info = {
            "name": "nvim-pilot",
            "required": False,
            "status": status,
            "available": True,
            "path": mcp_adapter.executable_path(),
            "version": mcp_adapter.version(),
            "compatible": compatible,
            "skills_subcommand": supported,
            "skills": entries,
            "advice": advice,
        }
        if status != "ok":
            diag("warning", "nvim_pilot_incompatible", f"nvim-pilot issue: {advice}")

    project_info = _project_section(config.cwd, mcp_adapter, skills_supported)

    required_ok = nvim_info["status"] == "ok" and lx_info["status"] == "ok"
    report: dict[str, Any] = {
        "schema": "nvim-forge.doctor/v1",
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "native_tools": {"nvim": nvim_info, "lx": lx_info, "git": git_info},
        "optional_tools": optional_tools,
        "nvim_pilot": mcp_info,
        "project": project_info,
        "required_ok": required_ok,
        "tested_tool_versions": {
            "nvim": "0.13.0-dev (local), minimum 0.10.0",
            "lux": "0.55.10",
            "nvim-pilot": "0.8.0",
        },
    }
    result = Result(
        data=report,
        diagnostics=report_diagnostics.diagnostics,
        exit_code=EXIT_OK if required_ok else EXIT_ENVIRONMENT,
    )

    lines = [
        f"nvim: {nvim_info['status']}"
        + (f" ({nvim_info.get('version')})" if nvim_info.get("version") else "")
        + (f" at {nvim_info.get('path')}" if nvim_info.get("path") else ""),
        f"lx: {lx_info['status']}"
        + (f" ({lx_info.get('version')})" if lx_info.get("version") else "")
        + (f" at {lx_info.get('path')}" if lx_info.get("path") else ""),
        f"git: {git_info['status']}",
        f"nvim-pilot: {mcp_info['status']}"
        + (f" ({mcp_info.get('version')})" if mcp_info.get("version") else "")
        + (f" skills={'ok' if skills_supported else 'unavailable'}"),
        "optional: "
        + ", ".join(
            f"{name}={'ok' if info['status'] == 'ok' else info['status']}"
            for name, info in optional_tools.items()
        ),
    ]
    if project_info["detected"]:
        configs = project_info["client_configs"] or {}
        skills = project_info["skills"] or {}
        lines.append(
            "project: "
            f"claude={configs['claude_code']['status']}, "
            f"codex={configs['codex']['status']}, "
            f".agents/skills={skills['agents']['status']}, "
            f".claude/skills={skills['claude_code']['status']}"
        )
        lines.append(
            "trust: client approval is still required; static checks cannot prove MCP connectivity"
        )
    else:
        lines.append("project: no generated project detected in current directory")
    if not required_ok:
        lines.append("result: required tools missing or incompatible (exit 3)")
    else:
        lines.append("result: required toolchain OK")
    result.message = "\n".join(lines)
    return result
