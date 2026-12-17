"""Scaffolding workflows: templates listing, project creation and init."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from nvim_forge.adapters import GitAdapter, NeovimAdapter, minimal_env
from nvim_forge.adapters.nvim_mcp import EXPECTED_SKILLS
from nvim_forge.adapters.versions import parse_version, version_at_least
from nvim_forge.config import AppConfig
from nvim_forge.errors import (
    EnvironmentProblemError,
    PathSafetyError,
    ScaffoldConflictError,
    TemplateError,
    UsageError,
)
from nvim_forge.paths import (
    atomic_write_bytes,
    ensure_within_root,
    resolve_target_directory,
    safe_join,
)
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

PROJECT_METADATA = ".nvim-forge.json"
METADATA_SCHEMA_VERSION = "1"
_NAMES_FIELDS = (
    "project_name",
    "repo_name",
    "namespace",
    "module",
    "plugin_file",
    "command_name",
    "rock_package",
    "entry_module",
)


def _require_neovim(config: AppConfig, *, minimum_version: str | None = None) -> NeovimAdapter:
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
    if minimum_version is not None:
        minimum = parse_version(minimum_version)
        if minimum is None:
            raise TemplateError(f"invalid template minimum Neovim version: {minimum_version!r}")
        if probe.version_tuple is None or not version_at_least(probe.version_tuple, minimum):
            raise EnvironmentProblemError(
                f"nvim {probe.version or 'unknown'} is older than template minimum "
                f"{minimum_version}",
                code="nvim_incompatible",
                hint=f"Install Neovim >= {minimum_version} or choose a compatible template.",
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


def _metadata_content(manifest: TemplateManifest, names: ProjectNames) -> str:
    payload = {
        "schema_version": METADATA_SCHEMA_VERSION,
        "generator": f"nvim-forge {GENERATOR_VERSION}",
        "template": manifest.id,
        "project_name": names.project_name,
        "names": names.to_dict(),
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _metadata_names(payload: dict[str, Any]) -> ProjectNames | None:
    names = payload.get("names")
    if not isinstance(names, dict):
        return None
    if not all(isinstance(names.get(key), str) and names[key] for key in _NAMES_FIELDS):
        return None
    return ProjectNames(**{key: str(names[key]) for key in _NAMES_FIELDS})


def _read_project_metadata(root: Path) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    path = root / PROJECT_METADATA
    if not os.path.lexists(path):
        return None, []
    if path.is_symlink() or not path.is_file():
        return None, [
            {
                "path": PROJECT_METADATA,
                "kind": "path_type_conflict",
                "message": "project metadata is a symlink or not a regular file",
            }
        ]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, [
            {
                "path": PROJECT_METADATA,
                "kind": "metadata_invalid",
                "message": f"project metadata is not valid JSON: {exc}",
            }
        ]
    if not isinstance(payload, dict):
        return None, [
            {
                "path": PROJECT_METADATA,
                "kind": "metadata_invalid",
                "message": "project metadata must be a JSON object",
            }
        ]
    template_id = payload.get("template")
    available = {manifest.id for manifest in list_templates()}
    if not isinstance(template_id, str) or template_id not in available:
        return None, [
            {
                "path": PROJECT_METADATA,
                "kind": "metadata_invalid",
                "message": "project metadata has an unknown template identifier",
            }
        ]
    if _metadata_names(payload) is None:
        return None, [
            {
                "path": PROJECT_METADATA,
                "kind": "metadata_invalid",
                "message": "project metadata is missing complete project names",
            }
        ]
    return payload, []


def _detect_template_id(root: Path, names: ProjectNames) -> str:
    markers = {
        "library": "tests/pure_lua_spec.lua",
        "tui": f"lua/{names.namespace}/panel.lua",
        "agent": f"lua/{names.namespace}/session.lua",
        "rpc": f"lua/{names.namespace}/framing.lua",
    }
    matches = [template_id for template_id, rel in markers.items() if (root / rel).is_file()]
    if len(matches) == 1:
        return matches[0]
    return "basic"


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
    nvim_adapter = _require_neovim(config, minimum_version=manifest.min_nvim)
    mcp_adapter = None if no_mcp else mcp.precheck_nvim_mcp(config)
    rendered = _render(manifest, names)
    validate_rendered_lua_syntax(nvim_adapter, rendered, env=minimal_env(config.env))

    file_entries = [
        {"path": item.path, "role": item.role, "status": "would_create"} for item in rendered.files
    ]
    file_entries.append(
        {"path": PROJECT_METADATA, "role": "config", "status": "would_create"}
    )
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
        metadata_path = safe_join(staging, PROJECT_METADATA)
        metadata_path.write_text(
            _metadata_content(manifest, names), encoding="utf-8", newline="\n"
        )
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
        self.created_files: dict[Path, tuple[str, int, int]] = {}
        self.created_dirs: list[Path] = []
        self.backups: dict[Path, tuple[bytes, str]] = {}
        self.skill_dirs: list[dict[str, Any]] = []

    def _ensure_dir(self, directory: Path) -> None:
        missing: list[Path] = []
        current = directory
        while not os.path.lexists(current):
            missing.append(current)
            if current.parent == current:
                break
            current = current.parent
        for item in reversed(missing):
            try:
                item.mkdir()
            except FileExistsError:
                if item.is_symlink() or not item.is_dir():
                    raise
                continue
            self.created_dirs.append(item)

    @staticmethod
    def _same_regular(path: Path, dev: int, ino: int, sha: str) -> bool:
        try:
            info = path.lstat()
        except OSError:
            return False
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (dev, ino):
            return False
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() == sha
        except OSError:
            return False

    @staticmethod
    def _regular_sha(path: Path) -> str | None:
        try:
            info = path.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None

    def write_new(self, path: Path, content: str) -> None:
        self._ensure_dir(path.parent)
        data = content.encode("utf-8")
        try:
            handle = path.open("x", encoding="utf-8", newline="\n")
        except Exception:
            # Never unlink here: exclusive open failed before this transaction
            # created anything (for example FileExistsError from a concurrent writer).
            raise
        try:
            with handle:
                info = os.fstat(handle.fileno())
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            with contextlib.suppress(OSError):
                current = path.lstat()
                if stat.S_ISREG(current.st_mode) and (
                    current.st_dev,
                    current.st_ino,
                ) == (info.st_dev, info.st_ino):
                    path.unlink()
            raise
        self.created_files[path] = (
            hashlib.sha256(data).hexdigest(),
            info.st_dev,
            info.st_ino,
        )

    def write_replace(self, path: Path, content: str) -> None:
        self._ensure_dir(path.parent)
        data = content.encode("utf-8")
        existed = os.path.lexists(path)
        if existed:
            self.backups[path] = (path.read_bytes(), hashlib.sha256(data).hexdigest())
        atomic_write_bytes(path, data, overwrite=True)
        if not existed:
            info = path.lstat()
            self.created_files[path] = (
                hashlib.sha256(data).hexdigest(),
                info.st_dev,
                info.st_ino,
            )

    def record_skill_dir(self, directory: Path, before: set[str], existed: bool) -> None:
        self.skill_dirs.append(
            {
                "directory": directory,
                "before": before,
                "existed": existed,
                "created": {},
            }
        )

    def finish_skill_dir(self, directory: Path) -> None:
        record = next(
            (item for item in reversed(self.skill_dirs) if item["directory"] == directory),
            None,
        )
        if record is None or directory.is_symlink() or not directory.is_dir():
            return
        before: set[str] = record["before"]
        created: dict[Path, tuple[str, int, int]] = record["created"]
        for path in sorted(directory.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(directory).as_posix()
            if rel in before or rel.split("/", 1)[0] not in EXPECTED_SKILLS:
                continue
            try:
                info = path.lstat()
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            created[path] = (digest, info.st_dev, info.st_ino)

    def commit(self) -> None:
        self.created_files.clear()
        self.created_dirs.clear()
        self.backups.clear()
        self.skill_dirs.clear()

    def rollback(self) -> None:
        for record in reversed(self.skill_dirs):
            directory: Path = record["directory"]
            if directory.is_symlink() or not directory.is_dir():
                continue
            for path, (digest, dev, ino) in reversed(list(record["created"].items())):
                if self._same_regular(path, dev, ino, digest):
                    path.unlink(missing_ok=True)
            for item in sorted(
                (p for p in directory.rglob("*") if p.is_dir() and not p.is_symlink()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                with contextlib.suppress(OSError):
                    item.rmdir()
            if not record["existed"]:
                with contextlib.suppress(OSError):
                    directory.rmdir()
        for path, (data, written_sha) in self.backups.items():
            if self._regular_sha(path) == written_sha:
                with contextlib.suppress(OSError):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(path, data, overwrite=True)
        for path, (digest, dev, ino) in reversed(list(self.created_files.items())):
            if self._same_regular(path, dev, ino, digest):
                path.unlink(missing_ok=True)
        for directory in sorted(set(self.created_dirs), key=lambda p: len(p.parts), reverse=True):
            with contextlib.suppress(OSError):
                directory.rmdir()
        self.commit()


def run_init(
    config: AppConfig,
    *,
    path: Path | None = None,
    template: str | None = None,
    no_mcp: bool = False,
    dry_run: bool = False,
) -> Result[dict[str, Any]]:
    root_raw = path if path is not None else config.cwd
    root_path = Path(root_raw).expanduser()
    if not root_path.exists() or not root_path.is_dir():
        raise UsageError(f"project directory does not exist or is not a directory: {root_path}")
    root = root_path.resolve()
    metadata, metadata_conflicts = _read_project_metadata(root)
    if template is not None:
        template_id = template
    elif metadata is not None:
        template_id = str(metadata["template"])
    else:
        template_id = "basic"
    if metadata is not None:
        stored_names = _metadata_names(metadata)
        assert stored_names is not None
        names = stored_names
    else:
        name = _infer_existing_name(root)
        names = normalize_names(name)
    if template is None and metadata is None:
        template_id = _detect_template_id(root, names)
    manifest = load_template(template_id)
    nvim_adapter = _require_neovim(config, minimum_version=manifest.min_nvim)
    mcp_adapter = None if no_mcp else mcp.precheck_nvim_mcp(config)
    rendered = _render(manifest, names)
    validate_rendered_lua_syntax(nvim_adapter, rendered, env=minimal_env(config.env))

    conflicts: list[dict[str, str]] = list(metadata_conflicts)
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
                try:
                    if skill_creates.get(rel):
                        result = mcp_adapter.install_skills(directory)
                        if not result.ok:
                            combined = f"{result.stdout}\n{result.stderr}".lower()
                            if result.returncode == 1 and "conflict" in combined:
                                raise ScaffoldConflictError(
                                    f"nvim-mcp reported conflicting files under {rel}",
                                    details={
                                        "conflicts": [{"path": rel, "kind": "skill_conflict"}]
                                    },
                                )
                            raise EnvironmentProblemError(
                                f"failed to install skills into {rel}: {result.summary()}",
                                code="skill_install_failed",
                            )
                finally:
                    tx.finish_skill_dir(directory)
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
