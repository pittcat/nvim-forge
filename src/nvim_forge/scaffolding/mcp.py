"""Project MCP configuration merging and nvim-pilot skill installation helpers."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit

from nvim_forge.adapters import NvimPilotAdapter, minimal_env
from nvim_forge.adapters.nvim_pilot import EXPECTED_SKILLS, SkillEntry, required_skill_resources
from nvim_forge.config import AppConfig
from nvim_forge.errors import (
    EnvironmentProblemError,
    ScaffoldConflictError,
    TemplateError,
)

CLAUDE_SERVER: dict[str, Any] = {
    "type": "stdio",
    "command": "nvim-pilot",
    "args": ["--connect", "auto"],
}
CODEX_COMMAND = "nvim-pilot"
CODEX_ARGS = ["--connect", "auto"]
PENDING_CLIENT_CONFIRMATION = (
    "Client trust/approval is still required in Claude Code and Codex; "
    "static file checks cannot prove the MCP server is connected or tools callable."
)


@dataclass(frozen=True)
class ConfigPlan:
    path: str
    status: str  # create | update | unchanged | conflict
    content: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "status": self.status,
            "message": self.message,
        }


def precheck_nvim_pilot(config: AppConfig) -> NvimPilotAdapter:
    """Verify nvim-pilot binary, version and skills subcommand before writing."""
    adapter = NvimPilotAdapter(config.tools.nvim_pilot, env=minimal_env(config.env))
    hint = (
        "Install a compatible nvim-pilot >= 0.8.0 so `nvim-pilot skills list` works, "
        "then retry; or pass --no-mcp to skip MCP configs/skills and run "
        "`nvim-forge init` later without --no-mcp to add them."
    )
    if not adapter.is_available():
        raise EnvironmentProblemError(
            "nvim-pilot is required for default new/init",
            code="nvim_pilot_unavailable",
            hint=hint,
        )
    compatible, reason = adapter.compatibility()
    if not compatible:
        raise EnvironmentProblemError(
            f"nvim-pilot is incompatible: {reason or 'unknown version'}",
            code="nvim_pilot_incompatible",
            hint=hint,
        )
    supported, error = adapter.skills_supported()
    if not supported:
        raise EnvironmentProblemError(
            f"nvim-pilot skills subcommand is unavailable: {error or 'unknown error'}",
            code="nvim_pilot_skills_unavailable",
            hint=hint,
        )
    return adapter


def skills_entries(adapter: NvimPilotAdapter) -> list[SkillEntry]:
    ok, entries, _error = adapter.skills_list()
    return entries if ok else []


def _claude_server_matches(existing: Any) -> bool:
    if not isinstance(existing, dict):
        return False
    if existing.get("command") != "nvim-pilot":
        return False
    args = existing.get("args")
    if not isinstance(args, list) or list(args) != CLAUDE_SERVER["args"]:
        return False
    server_type = existing.get("type")
    return server_type in (None, "stdio")


def plan_claude_config(root: Path) -> ConfigPlan:
    rel = ".mcp.json"
    path = root / rel
    if not path.exists():
        content = json.dumps({"mcpServers": {"nvim": CLAUDE_SERVER}}, indent=2, ensure_ascii=False)
        return ConfigPlan(path=rel, status="create", content=content + "\n")
    if path.is_symlink() or not path.is_file():
        return ConfigPlan(path=rel, status="conflict", message="path is not a regular file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return ConfigPlan(path=rel, status="conflict", message=f"cannot parse JSON: {exc}")
    if not isinstance(data, dict):
        return ConfigPlan(path=rel, status="conflict", message="top-level JSON must be an object")
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    if not isinstance(servers, dict):
        return ConfigPlan(path=rel, status="conflict", message="mcpServers must be an object")
    existing = servers.get("nvim")
    if existing is not None:
        if _claude_server_matches(existing):
            return ConfigPlan(path=rel, status="unchanged")
        return ConfigPlan(
            path=rel,
            status="conflict",
            message="mcpServers.nvim exists with different content",
        )
    servers["nvim"] = dict(CLAUDE_SERVER)
    content = json.dumps(data, indent=2, ensure_ascii=False)
    return ConfigPlan(path=rel, status="update", content=content + "\n")


def _codex_server_matches(existing: Any) -> bool:
    if not isinstance(existing, dict):
        return False
    if existing.get("command") != CODEX_COMMAND:
        return False
    args = existing.get("args")
    return isinstance(args, list) and list(args) == CODEX_ARGS


def plan_codex_config(root: Path) -> ConfigPlan:
    rel = ".codex/config.toml"
    path = root / rel
    if not path.exists():
        content = f'[mcp_servers.nvim]\ncommand = "{CODEX_COMMAND}"\nargs = ["--connect", "auto"]\n'
        return ConfigPlan(path=rel, status="create", content=content)
    if path.is_symlink() or not path.is_file():
        return ConfigPlan(path=rel, status="conflict", message="path is not a regular file")
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return ConfigPlan(path=rel, status="conflict", message=f"cannot parse TOML: {exc}")
    servers = data.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        return ConfigPlan(path=rel, status="conflict", message="mcp_servers must be a table")
    existing = servers.get("nvim") if isinstance(servers, dict) else None
    if existing is not None:
        if _codex_server_matches(existing):
            return ConfigPlan(path=rel, status="unchanged")
        return ConfigPlan(
            path=rel,
            status="conflict",
            message="mcp_servers.nvim exists with different content",
        )
    try:
        doc = tomlkit.parse(text)
        mcp = doc.get("mcp_servers")
        if mcp is None:
            mcp = tomlkit.table()
            doc["mcp_servers"] = mcp
        server = tomlkit.table()
        server["command"] = CODEX_COMMAND
        args_array = tomlkit.array()
        for arg in CODEX_ARGS:
            args_array.append(arg)
        server["args"] = args_array
        mcp["nvim"] = server
        new_text = tomlkit.dumps(doc)
        tomllib.loads(new_text)
    except Exception as exc:  # normalize parse errors into conflicts
        return ConfigPlan(path=rel, status="conflict", message=f"cannot merge TOML: {exc}")
    if not new_text.endswith("\n"):
        new_text += "\n"
    return ConfigPlan(path=rel, status="update", content=new_text)


def plan_mcp_configs(root: Path) -> list[ConfigPlan]:
    return [plan_claude_config(root), plan_codex_config(root)]


def snapshot_files(directory: Path) -> set[str]:
    if not directory.is_dir():
        return set()
    return {
        str(path.relative_to(directory))
        for path in directory.rglob("*")
        if path.is_file() or path.is_symlink()
    }


def skill_tree_hashes(directory: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            rel = str(path.relative_to(directory))
            hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def expected_skill_hashes(directory: Path) -> dict[str, str]:
    """Hashes limited to nvim-pilot managed skills (ignores third-party skills)."""
    hashes: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = str(path.relative_to(directory))
        top = rel.split(os.sep, 1)[0]
        if top in EXPECTED_SKILLS and os.sep in rel:
            hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def verify_skill_dirs(root: Path, dirs: list[str] | tuple[str, ...]) -> list[str]:
    """Verify expected skills exist and all directories carry identical content."""
    problems: list[str] = []
    reference_hashes: dict[str, str] | None = None
    reference_dir: str | None = None
    for rel in dirs:
        directory = root / rel
        if not directory.is_dir():
            problems.append(f"{rel}: directory missing")
            continue
        for name in EXPECTED_SKILLS:
            skill_dir = directory / name
            skill_file = skill_dir / "SKILL.md"
            if not skill_file.is_file():
                problems.append(f"{rel}: missing {name}/SKILL.md")
                continue
            for resource in required_skill_resources(skill_dir):
                resource_file = skill_dir / resource
                if not resource_file.is_file() or resource_file.is_symlink():
                    problems.append(f"{rel}: missing {name}/{resource}")
        hashes = expected_skill_hashes(directory)
        if not hashes:
            problems.append(f"{rel}: no skill files installed")
            continue
        if reference_hashes is None:
            reference_hashes = hashes
            reference_dir = rel
        elif hashes != reference_hashes:
            only_here = sorted(set(hashes) - set(reference_hashes))
            only_ref = sorted(set(reference_hashes) - set(hashes))
            changed = sorted(
                key
                for key in set(hashes) & set(reference_hashes)
                if hashes[key] != reference_hashes[key]
            )
            problems.append(
                f"{rel} differs from {reference_dir} "
                f"(only here: {only_here[:3]}, only ref: {only_ref[:3]}, changed: {changed[:3]})"
            )
    return problems


def install_project_skills(
    adapter: NvimPilotAdapter,
    root: Path,
    dirs: list[str] | tuple[str, ...],
    *,
    verify: bool = True,
) -> dict[str, Any]:
    """Install all nvim-pilot skills into each directory and verify contents."""
    results: dict[str, Any] = {}
    for rel in dirs:
        target = root / rel
        result = adapter.install_skills(target)
        if not result.ok:
            combined = f"{result.stdout}\n{result.stderr}".lower()
            if result.returncode == 1 and "conflict" in combined:
                raise ScaffoldConflictError(
                    f"nvim-pilot reported conflicting files under {rel}",
                    details={"conflicts": [{"path": rel, "kind": "skill_conflict"}]},
                )
            raise EnvironmentProblemError(
                f"failed to install nvim-pilot skills into {rel}: {result.summary()}",
                code="skill_install_failed",
            )
        results[rel] = {
            "status": "installed",
            "files": len(expected_skill_hashes(target)),
        }
    if verify:
        problems = verify_skill_dirs(root, dirs)
        if problems:
            raise TemplateError(
                "installed skills verification failed: " + "; ".join(problems),
                details={"problems": problems},
            )
    return results
