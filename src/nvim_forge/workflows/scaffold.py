"""Scaffolding workflows: templates listing, project creation and init."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from nvim_forge.adapters import GitAdapter, NeovimAdapter, minimal_env
from nvim_forge.config import AppConfig
from nvim_forge.errors import (
    EnvironmentProblemError,
    PathSafetyError,
    ScaffoldConflictError,
    TemplateError,
    UsageError,
)
from nvim_forge.paths import ensure_within_root, resolve_target_directory, safe_join
from nvim_forge.result import DiagnosticLevel, Result
from nvim_forge.scaffolding import mcp
from nvim_forge.scaffolding.manifest import TemplateManifest, list_templates, load_template
from nvim_forge.scaffolding.naming import ProjectNames, normalize_names
from nvim_forge.scaffolding.render import (
    GENERATOR_VERSION,
    RenderedProject,
    render_project,
)
from nvim_forge.scaffolding.validate import (
    validate_rendered_lua_syntax,
    validate_rendered_structure,
)


def _require_neovim(config: AppConfig) -> NeovimAdapter:
    adapter = NeovimAdapter(config.tools.nvim, env=minimal_env(config.env))
    if not adapter.is_available():
        raise EnvironmentProblemError(
            "nvim is required to validate generated Lua templates",
            code="nvim_missing",
            hint="Install Neovim >= 0.10 or set NVIM_FORGE_NVIM, then retry.",
        )
    probe = adapter.probe(env=minimal_env(config.env))
    if not probe.compatible:
        raise EnvironmentProblemError(
            "nvim is incompatible: " + "; ".join(probe.issues),
            code="nvim_incompatible",
            hint="Install Neovim >= 0.10 with LuaJIT, then retry.",
        )
    return adapter


def _render(manifest: TemplateManifest, names: ProjectNames) -> RenderedProject:
    rendered = render_project(
        manifest,
        names,
        generator_version=GENERATOR_VERSION,
        version="0.1.0",
    )
    validate_rendered_structure(rendered)
    return rendered


def run_templates() -> Result[dict[str, Any]]:
    templates = [manifest.to_public_dict() for manifest in list_templates()]
    lines = [
        f"{item['id']}: {item['description']} (nvim >= {item['min_nvim']}, "
        f"capabilities: {', '.join(item['capabilities'])})"
        for item in templates
    ]
    return Result(data={"templates": templates}, message="\n".join(lines))


def _write_rendered_files(root: Path, rendered: RenderedProject) -> list[str]:
    paths: list[str] = []
    for item in rendered.files:
        dest = safe_join(root, item.path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(item.content, encoding="utf-8", newline="\n")
        paths.append(item.path)
    return paths


def _mcp_result_data(
    *,
    enabled: bool,
    installed: bool,
    config_files: list[str],
    skill_dirs: list[str],
    skill_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "enabled": enabled,
        "installed": installed,
        "configs": list(config_files) if enabled else [],
        "skill_dirs": list(skill_dirs) if enabled else [],
        "skills": skill_counts or {},
        "pending_client_confirmation": mcp.PENDING_CLIENT_CONFIRMATION if enabled else None,
    }
    if not enabled:
        data["note"] = (
            "--no-mcp skipped MCP configs and project skills; run "
            "`nvim-forge init` without --no-mcp later to add them."
        )
    return data


def _new_summary(
    names: ProjectNames, target: Path, files: list[dict[str, str]], dry_run: bool
) -> str:
    verb = "Would create" if dry_run else "Created"
    lines = [
        f"{verb} project {names.project_name} at {target}",
        f"namespace: {names.namespace} | command: :{names.command_name} | "
        f"rock: {names.rock_package} | entry: {names.entry_module}",
        f"files: {len(files)}",
    ]
    return "\n".join(lines)


def run_new(
    config: AppConfig,
    *,
    name: str,
    template: str = "basic",
    path: Path | None = None,
    no_mcp: bool = False,
    dry_run: bool = False,
) -> Result[dict[str, Any]]:
    names = normalize_names(name)
    manifest = load_template(template)
    base = path if path is not None else config.cwd
    target = resolve_target_directory(base, name)
    nvim_adapter = _require_neovim(config)
    mcp_adapter = None if no_mcp else mcp.precheck_nvim_mcp(config)
    rendered = _render(manifest, names)
    validate_rendered_lua_syntax(nvim_adapter, rendered, env=minimal_env(config.env))

    file_entries = [
        {"path": item.path, "role": item.role, "status": "would_create"} for item in rendered.files
    ]
    if dry_run:
        mcp_data = _mcp_result_data(
            enabled=not no_mcp,
            installed=False,
            config_files=list(manifest.mcp_files),
            skill_dirs=list(manifest.mcp_skill_dirs),
        )
        mcp_data["planned"] = True
        return Result(
            data={
                "dry_run": True,
                "template": manifest.id,
                "target": str(target),
                "names": names.to_dict(),
                "files": file_entries,
                "mcp": mcp_data,
                "git": {"initialized": False, "dry_run": True},
                "manifest": rendered.to_manifest_dict(),
            },
            message=_new_summary(names, target, file_entries, True),
        )

    try:
        staging = Path(tempfile.mkdtemp(prefix=".nvim-forge-", dir=target.parent))
    except PermissionError as exc:
        raise PathSafetyError(
            f"target parent directory is not writable: {target.parent}",
            code="target_not_writable",
            hint="Check directory permissions or choose another --path directory.",
        ) from exc
    except OSError as exc:
        raise PathSafetyError(
            f"cannot prepare a staging directory in {target.parent}: {exc.strerror or exc}",
            code="target_not_writable",
            hint="Check directory permissions and free space, or choose another --path.",
        ) from exc
    moved = False
    try:
        _write_rendered_files(staging, rendered)
        mcp_data = _mcp_result_data(
            enabled=not no_mcp,
            installed=False,
            config_files=list(manifest.mcp_files),
            skill_dirs=list(manifest.mcp_skill_dirs),
        )
        if not no_mcp and mcp_adapter is not None:
            for plan in mcp.plan_mcp_configs(staging):
                if plan.status not in {"create", "update"} or plan.content is None:
                    raise TemplateError(
                        f"unexpected MCP config plan in empty staging: {plan.status}"
                    )
                dest = safe_join(staging, plan.path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(plan.content, encoding="utf-8", newline="\n")
            skill_counts = mcp.install_project_skills(
                mcp_adapter,
                staging,
                list(manifest.mcp_skill_dirs),
            )
            mcp_data = _mcp_result_data(
                enabled=True,
                installed=True,
                config_files=list(manifest.mcp_files),
                skill_dirs=list(manifest.mcp_skill_dirs),
                skill_counts={key: int(value["files"]) for key, value in skill_counts.items()},
            )
        # Validate syntax from the actual staged tree as a final gate.
        lua_paths = [
            safe_join(staging, item.path) for item in rendered.files if item.path.endswith(".lua")
        ]
        syntax_result = nvim_adapter.check_lua_syntax(lua_paths, env=minimal_env(config.env))
        if not syntax_result.ok:
            raise TemplateError(
                "staged Lua failed Neovim syntax validation: " + syntax_result.summary()
            )
        os.rename(staging, target)
        moved = True
    finally:
        if not moved:
            shutil.rmtree(staging, ignore_errors=True)

    diagnostics: list[tuple[DiagnosticLevel, str, str]] = []
    git_info: dict[str, Any] = {"initialized": False, "available": False}
    git_adapter = GitAdapter(config.tools.git, env=minimal_env(config.env))
    if git_adapter.is_available():
        git_info["available"] = True
        init_result = git_adapter.init(target, env=minimal_env(config.env))
        if init_result.ok:
            git_info["initialized"] = True
        else:
            git_info["error"] = init_result.summary()
            diagnostics.append(("warning", "git_init_failed", init_result.summary()))
    else:
        diagnostics.append(
            ("warning", "git_missing", "git not found; project was not git-initialized")
        )

    result = Result(
        data={
            "dry_run": False,
            "template": manifest.id,
            "target": str(target),
            "names": names.to_dict(),
            "files": [{**entry, "status": "created"} for entry in file_entries],
            "mcp": mcp_data,
            "git": git_info,
            "manifest": rendered.to_manifest_dict(),
        },
        message=_new_summary(names, target, file_entries, False)
        + (
            "\nMCP configs/skills installed; client trust confirmation is still required."
            if not no_mcp
            else "\nMCP configs/skills skipped (--no-mcp)."
        ),
    )
    for level, code, message in diagnostics:
        result.add_diagnostic(level, code, message)
    return result


def _infer_existing_name(root: Path) -> str:
    try:
        normalize_names(root.name)
        return root.name
    except PathSafetyError:
        pass
    lux_toml = root / "lux.toml"
    if lux_toml.is_file():
        try:
            data = tomllib.loads(lux_toml.read_text(encoding="utf-8"))
            package = data.get("package")
            if isinstance(package, str) and package.strip():
                return package.strip()
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return root.name


class _Transaction:
    """Tracks created/updated paths so a failed init can roll back its own changes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.created_files: list[Path] = []
        self.created_dirs: list[Path] = []
        self.backups: dict[Path, bytes] = {}
        self.skill_dirs: list[tuple[Path, set[str], bool]] = []

    def _ensure_dir(self, directory: Path) -> None:
        missing: list[Path] = []
        current = directory
        while not current.exists():
            missing.append(current)
            if current.parent == current:
                break
            current = current.parent
        for item in reversed(missing):
            item.mkdir()
            self.created_dirs.append(item)

    def write_new(self, path: Path, content: str) -> None:
        self._ensure_dir(path.parent)
        try:
            with path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self.created_files.append(path)

    def write_replace(self, path: Path, content: str) -> None:
        self._ensure_dir(path.parent)
        existed = path.exists()
        if existed:
            self.backups[path] = path.read_bytes()
        temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
        temp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temp, path)
        if not existed:
            self.created_files.append(path)

    def record_skill_dir(self, directory: Path, before: set[str], existed: bool) -> None:
        self.skill_dirs.append((directory, before, existed))

    def commit(self) -> None:
        self.created_files.clear()
        self.created_dirs.clear()
        self.backups.clear()
        self.skill_dirs.clear()

    def rollback(self) -> None:
        for directory, before, existed in reversed(self.skill_dirs):
            if not directory.exists():
                continue
            current = list(directory.rglob("*"))
            for item in sorted(current, reverse=True):
                if item.is_file() or item.is_symlink():
                    rel = str(item.relative_to(directory))
                    if rel not in before:
                        item.unlink(missing_ok=True)
                elif item.is_dir():
                    with contextlib.suppress(OSError):
                        item.rmdir()
            if not existed:
                shutil.rmtree(directory, ignore_errors=True)
        for path, data in self.backups.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for path in reversed(self.created_files):
            path.unlink(missing_ok=True)
        for directory in sorted(set(self.created_dirs), key=lambda p: len(p.parts), reverse=True):
            with contextlib.suppress(OSError):
                directory.rmdir()
        self.commit()


def run_init(
    config: AppConfig,
    *,
    path: Path | None = None,
    no_mcp: bool = False,
    dry_run: bool = False,
) -> Result[dict[str, Any]]:
    root_raw = path if path is not None else config.cwd
    root_path = Path(root_raw).expanduser()
    if not root_path.exists() or not root_path.is_dir():
        raise UsageError(f"project directory does not exist or is not a directory: {root_path}")
    root = root_path.resolve()
    name = _infer_existing_name(root)
    names = normalize_names(name)
    manifest = load_template("basic")
    nvim_adapter = _require_neovim(config)
    mcp_adapter = None if no_mcp else mcp.precheck_nvim_mcp(config)
    rendered = _render(manifest, names)
    validate_rendered_lua_syntax(nvim_adapter, rendered, env=minimal_env(config.env))

    conflicts: list[dict[str, str]] = []
    file_entries: list[dict[str, str]] = []
    creates: list[tuple[str, str, str]] = []  # path, content, role
    config_updates: list[tuple[str, str]] = []

    for item in rendered.files:
        try:
            dest = ensure_within_root(root, root / item.path)
        except PathSafetyError:
            conflicts.append(
                {"path": item.path, "kind": "path_escape", "message": "path escapes project root"}
            )
            continue
        if not os.path.lexists(dest):
            creates.append((item.path, item.content, item.role))
            file_entries.append({"path": item.path, "role": item.role, "status": "create"})
            continue
        if dest.is_symlink() or not dest.is_file():
            conflicts.append(
                {
                    "path": item.path,
                    "kind": "path_type_conflict",
                    "message": "existing path is a symlink or directory where a file is expected",
                }
            )
            continue
        existing = dest.read_bytes()
        if existing == item.content.encode("utf-8"):
            file_entries.append({"path": item.path, "role": item.role, "status": "unchanged"})
        elif item.role in {"implementation", "config"}:
            file_entries.append({"path": item.path, "role": item.role, "status": "preserved"})
        else:
            conflicts.append(
                {
                    "path": item.path,
                    "kind": "file_conflict",
                    "message": "existing engineering file differs; nvim-forge never overwrites it",
                }
            )
            file_entries.append({"path": item.path, "role": item.role, "status": "conflict"})

    mcp_data = _mcp_result_data(
        enabled=not no_mcp,
        installed=False,
        config_files=list(manifest.mcp_files),
        skill_dirs=list(manifest.mcp_skill_dirs),
    )
    skill_creates: dict[str, list[str]] = {}
    if not no_mcp and mcp_adapter is not None:
        config_plans = mcp.plan_mcp_configs(root)
        for plan in config_plans:
            if plan.status == "conflict":
                conflicts.append(
                    {
                        "path": plan.path,
                        "kind": "config_conflict",
                        "message": plan.message or "cannot merge configuration",
                    }
                )
            elif plan.status in {"create", "update"} and plan.content is not None:
                config_updates.append((plan.path, plan.content))
                file_entries.append({"path": plan.path, "role": "config", "status": plan.status})
            else:
                file_entries.append({"path": plan.path, "role": "config", "status": "unchanged"})
        for rel in manifest.mcp_skill_dirs:
            plan = mcp_adapter.inspect_skills_dir(root / rel)
            if plan.returncode not in {0, 1}:
                raise EnvironmentProblemError(
                    f"failed to inspect existing skills in {rel}: {plan.stderr.strip()}",
                    code="skill_inspect_failed",
                )
            if plan.conflicts:
                for conflict_path in plan.conflicts:
                    try:
                        rel_path = str(Path(conflict_path).resolve().relative_to(root))
                    except ValueError:
                        rel_path = conflict_path
                    conflicts.append(
                        {
                            "path": rel_path,
                            "kind": "skill_conflict",
                            "message": "existing skill file differs from nvim-mcp embedded copy",
                        }
                    )
            skill_creates[rel] = list(plan.creates)
            skill_info = {
                "path": rel,
                "status": "conflict"
                if plan.conflicts
                else ("complete" if plan.complete else "pending_install"),
                "missing_files": len(plan.creates),
            }
            mcp_data["skills"][rel] = skill_info

    if conflicts:
        raise ScaffoldConflictError(
            f"init stopped: {len(conflicts)} conflict(s); no files were written",
            hint=(
                "Resolve or remove the conflicting entries, or inspect with --dry-run, then retry."
            ),
            details={"conflicts": conflicts, "project_root": str(root), "dry_run": dry_run},
        )

    if dry_run:
        return Result(
            data={
                "dry_run": True,
                "project_root": str(root),
                "template": manifest.id,
                "names": names.to_dict(),
                "files": [
                    {
                        **entry,
                        "status": "would_create"
                        if entry["status"] == "create"
                        else entry["status"],
                    }
                    for entry in file_entries
                ],
                "mcp": {**mcp_data, "planned": True},
                "conflicts": [],
            },
            message=(
                f"Dry run for existing project {root}: "
                f"{sum(1 for e in file_entries if e['status'] == 'create')} file(s) created, "
                f"{sum(1 for e in file_entries if e['status'] == 'preserved')} preserved, "
                f"{sum(1 for e in file_entries if e['status'] == 'unchanged')} unchanged."
            ),
        )

    # Validate syntax again from a temp tree of rendered files (already done at render time).
    tx = _Transaction(root)
    try:
        for rel, content, _role in creates:
            tx.write_new(safe_join(root, rel), content)
        for rel, content in config_updates:
            tx.write_replace(safe_join(root, rel), content)
        if not no_mcp and mcp_adapter is not None:
            installed_counts: dict[str, int] = {}
            for rel in manifest.mcp_skill_dirs:
                directory = safe_join(root, rel)
                existed = directory.is_dir()
                before = mcp.snapshot_files(directory)
                tx.record_skill_dir(directory, before, existed)
                if skill_creates.get(rel):
                    result = mcp_adapter.install_skills(directory)
                    if not result.ok:
                        combined = f"{result.stdout}\n{result.stderr}".lower()
                        if result.returncode == 1 and "conflict" in combined:
                            raise ScaffoldConflictError(
                                f"nvim-mcp reported conflicting files under {rel}",
                                details={"conflicts": [{"path": rel, "kind": "skill_conflict"}]},
                            )
                        raise EnvironmentProblemError(
                            f"failed to install skills into {rel}: {result.summary()}",
                            code="skill_install_failed",
                        )
                hashes = mcp.expected_skill_hashes(directory)
                if not hashes:
                    raise TemplateError(f"skills directory {rel} is empty after install")
                installed_counts[rel] = len(hashes)
            problems = mcp.verify_skill_dirs(root, manifest.mcp_skill_dirs)
            if problems:
                raise TemplateError("skill verification failed: " + "; ".join(problems))
            mcp_data = _mcp_result_data(
                enabled=True,
                installed=True,
                config_files=list(manifest.mcp_files),
                skill_dirs=list(manifest.mcp_skill_dirs),
                skill_counts=installed_counts,
            )
        tx.commit()
    except Exception:
        tx.rollback()
        raise

    statuses = [entry["status"] for entry in file_entries]
    summary = (
        f"Initialized {root}: {statuses.count('create')} created, "
        f"{statuses.count('unchanged')} unchanged, {statuses.count('preserved')} preserved"
    )
    data = {
        "dry_run": False,
        "project_root": str(root),
        "template": manifest.id,
        "names": names.to_dict(),
        "files": file_entries,
        "mcp": mcp_data,
        "conflicts": [],
    }
    return Result(
        data=data,
        message=summary
        + (
            "\nMCP configs/skills installed; client trust confirmation is still required."
            if not no_mcp
            else "\nMCP configs/skills skipped (--no-mcp)."
        ),
    )


__all__ = ["run_init", "run_new", "run_templates"]
