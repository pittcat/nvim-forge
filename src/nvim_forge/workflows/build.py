"""Build workflow: validate a plugin project and emit dist/ release artifacts."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nvim_forge import __version__
from nvim_forge.adapters import (
    CommandRunner,
    GitAdapter,
    LuxAdapter,
    NeovimAdapter,
    minimal_env,
)
from nvim_forge.config import AppConfig
from nvim_forge.errors import (
    EXIT_BUILD,
    EXIT_OK,
    EnvironmentProblemError,
    UsageError,
)
from nvim_forge.paths import atomic_write_bytes, safe_join
from nvim_forge.result import DiagnosticLevel, Result
from nvim_forge.workflows.checks import run_check
from nvim_forge.workflows.isolated_env import create_isolated_env, find_project_root
from nvim_forge.workflows.test_runner import run_test

ARTIFACT_MANIFEST_SCHEMA = "nvim-forge-artifacts/v1"
DEFAULT_SOURCE_MTIME = 1704067200
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z][0-9A-Za-z.-]*)?$")
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
LUA_VERSIONS = frozenset({"5.1", "5.2", "5.3", "5.4", "5.5", "jit", "jit52"})


class _BuildStop(Exception):
    """Internal control flow carrying a documented build failure."""

    def __init__(self, code: str, message: str, *, exit_code: int = EXIT_BUILD) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


def release_tag_candidates(version: str) -> list[str]:
    return [f"v{version}", str(version)]


def resolve_existing_release_tag(adapter: Any, root: Path, version: str) -> tuple[str, bool]:
    """Return (tag_name, exists), preferring vX.Y.Z then X.Y.Z."""
    candidates = release_tag_candidates(version)
    for candidate in candidates:
        if adapter.tag_exists(root, candidate):
            return candidate, True
    return candidates[0], False


@dataclass
class _BuildRun:
    config: AppConfig
    root: Path
    requested_version: str | None
    lua_version: str
    run_sync: bool
    run_tests: bool
    run_check: bool
    verify_install: bool
    force: bool
    state: dict[str, Any] = field(default_factory=dict)
    stages: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    restrictions: list[str] = field(default_factory=list)
    diagnostics: list[tuple[DiagnosticLevel, str, str]] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)
    package: str | None = None
    version: str | None = None
    rock_version: str | None = None
    modules: dict[str, str] = field(default_factory=dict)
    tag: str | None = None
    commit_sha: str | None = None
    publishable: bool = True
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    isolated: Any = None
    lux_env: dict[str, str] = field(default_factory=dict)
    preexisting_rockspec: bytes | None = None
    preexisting_rockspec_existed: bool = False
    rockspec_touched: bool = False

    # -- helpers ---------------------------------------------------------

    def add_warning(self, code: str, message: str) -> None:
        self.warnings.append({"code": code, "message": message})
        self.diagnostics.append(("warning", code, message))

    def fail(self, code: str, message: str, *, exit_code: int = EXIT_BUILD) -> None:
        self.problems.append(message)
        self.diagnostics.append(("error", code, message))
        raise _BuildStop(code, message, exit_code=exit_code)

    def stage(self, stage_name: str, status: str, **extra: Any) -> None:
        entry: dict[str, Any] = {"name": stage_name, "status": status}
        entry.update(extra)
        self.stages.append(entry)

    def base_data(self) -> dict[str, Any]:
        return {
            "stage": "build",
            "project_root": str(self.root),
            "project_name": self.root.name,
            "package": self.package,
            "version": self.version,
            "rock_version": self.rock_version,
            "lua_version": self.lua_version,
            "lux_manifest": {
                "package": self.manifest.get("package"),
                "version": self.manifest.get("version"),
                "lua": self.manifest.get("lua"),
                "license": (self.manifest.get("description") or {}).get("license"),
            },
            "stages": self.stages,
            "problems": self.problems,
            "warnings": self.warnings,
            "artifacts": self.artifacts,
            "restrictions": self.restrictions,
            "luarocks_publishable": self.publishable,
            "source_tag": self.tag,
            "commit_sha": self.commit_sha,
            "manifest_path": self.state.get("manifest_path"),
            "manifest_sha256": self.state.get("manifest_sha256"),
        }

    def finish(
        self, exit_code: int = EXIT_OK, message: str | None = None
    ) -> Result[dict[str, Any]]:
        result = Result(data=self.base_data(), exit_code=exit_code, message=message)
        for level, code, text in self.diagnostics:
            result.add_diagnostic(level, code, text)
        return result

    # -- stages ----------------------------------------------------------

    def load_manifest(self) -> None:
        lux_path = self.root / "lux.toml"
        if not lux_path.is_file() or lux_path.is_symlink():
            self.stage("validate", "failed", detail="lux.toml is missing")
            self.fail("build_validation", "lux.toml is missing")
        try:
            self.manifest = tomllib.loads(lux_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            self.stage("validate", "failed", detail=f"lux.toml invalid: {exc}")
            self.fail("build_validation", f"lux.toml is invalid: {exc}")

        package = self.manifest.get("package")
        if not isinstance(package, str) or not PACKAGE_RE.match(package):
            self.stage("validate", "failed", detail="invalid or missing package name")
            self.fail(
                "build_validation",
                "lux.toml package must match [A-Za-z0-9][A-Za-z0-9._-]*",
            )
        self.package = package

        manifest_version = self.manifest.get("version")
        if not isinstance(manifest_version, str) or not manifest_version:
            self.stage("validate", "failed", detail="missing version in lux.toml")
            self.fail("build_validation", "lux.toml version is missing")
        release_version: str = self.requested_version or str(manifest_version)
        if not VERSION_RE.fullmatch(release_version):
            self.stage("validate", "failed", detail=f"invalid release version {release_version!r}")
            self.fail(
                "build_validation",
                f"release version {release_version!r} must be a concrete "
                "release version like 0.1.0",
            )
        self.version = release_version
        self.rock_version = f"{release_version}-1"

        lua_constraint = self.manifest.get("lua")
        if not isinstance(lua_constraint, str) or not lua_constraint.strip():
            self.stage("validate", "failed", detail="missing lua constraint in lux.toml")
            self.fail("build_validation", "lux.toml lua constraint is missing")

        source = self.manifest.get("source")
        if not isinstance(source, dict) or not isinstance(source.get("url"), str):
            self.stage("validate", "failed", detail="missing [source].url in lux.toml")
            self.fail("build_validation", "lux.toml [source].url is required for rockspec builds")

        build = self.manifest.get("build")
        if not isinstance(build, dict) or not isinstance(build.get("type"), str):
            self.stage("validate", "failed", detail="missing [build] in lux.toml")
            self.fail("build_validation", "lux.toml [build] table with a type is required")
        assert isinstance(build, dict)
        if build.get("type") != "builtin":
            self.fail(
                "build_validation",
                f"unsupported Lux build type {build.get('type')!r}; expected 'builtin'",
            )
        modules = build.get("modules")
        if not isinstance(modules, dict) or not modules:
            self.stage("validate", "failed", detail="[build.modules] is missing or empty")
            self.fail("build_validation", "lux.toml [build.modules] must list runtime modules")

        for module_name, rel_path in sorted(modules.items()):
            if not isinstance(module_name, str) or not isinstance(rel_path, str):
                self.fail("build_validation", "lux.toml [build.modules] entries must be strings")
            if not rel_path.endswith(".lua") or not rel_path.startswith("lua/"):
                self.fail(
                    "build_module_invalid",
                    f"module {module_name!r} must map to a lua/**.lua path (got {rel_path!r})",
                )
            try:
                module_file = safe_join(self.root, rel_path)
            except Exception as exc:
                self.fail("build_module_invalid", f"module {module_name!r}: {exc}")
            if not module_file.is_file():
                self.fail(
                    "build_module_missing",
                    f"module {module_name!r} points to missing file {rel_path}",
                )
            self.modules[str(module_name)] = rel_path

        # Lockfile + lua sources.
        if self.requested_version and self.requested_version != manifest_version:
            self.add_warning(
                "version_override",
                f"building release version {self.version} while lux.toml version is "
                f"{manifest_version}",
            )
        lock_path = self.root / "lux.lock"
        if not lock_path.is_file():
            self.stage("validate", "failed", detail="lux.lock is missing")
            self.fail(
                "build_validation",
                "lux.lock is missing (run `lx sync --lua-version 5.1`)",
            )
        try:
            lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.stage("validate", "failed", detail=f"lux.lock invalid: {exc}")
            self.fail("build_validation", f"lux.lock is invalid JSON: {exc}")
        if not isinstance(lock_data, dict) or "version" not in lock_data:
            self.stage("validate", "failed", detail="lux.lock structure invalid")
            self.fail("build_validation", "lux.lock is missing its version field")

        self._analyze_dependencies()
        self._validate_runtime_tree()
        self._validate_lua_syntax()
        self.stage(
            "validate",
            "passed",
            modules=len(self.modules),
            publishable=self.publishable,
        )

    def _analyze_dependencies(self) -> None:
        dependencies = self.manifest.get("dependencies")
        if dependencies is None:
            dependencies = {}
        if not isinstance(dependencies, dict):
            self.fail("build_validation", "lux.toml [dependencies] must be a table")
        self.runtime_rocks: list[str] = []
        self.runtime_git: list[dict[str, str]] = []
        for name, spec in sorted(dependencies.items()):
            if isinstance(spec, str):
                self.runtime_rocks.append(str(name))
            elif isinstance(spec, dict) and ("git" in spec or "path" in spec):
                source = str(spec.get("git") or spec.get("path"))
                version_spec = str(spec.get("version") or "")
                self.runtime_git.append(
                    {"name": str(name), "source": source, "version": version_spec}
                )
                self.publishable = False
                self.restrictions.append(
                    f"runtime dependency {name!r} is Git/local-only ({source}"
                    f"{' @ ' + version_spec if version_spec else ''}); "
                    "cannot be published to LuaRocks"
                )
            else:
                self.publishable = False
                self.restrictions.append(
                    f"runtime dependency {name!r} has an unsupported source specification"
                )
        test_dependencies = self.manifest.get("test_dependencies")
        if test_dependencies is None:
            test_dependencies = {}
        if not isinstance(test_dependencies, dict):
            self.fail("build_validation", "lux.toml [test_dependencies] must be a table")
        self.test_dependency_names = sorted(str(name) for name in test_dependencies)
        for item in self.runtime_git:
            self.add_warning(
                "luarocks_restricted",
                f"project depends on Git-only package {item['name']!r}; "
                "it is Git-only distribution and not LuaRocks publishable",
            )

    def _runtime_files(self) -> list[tuple[str, Path]]:
        files: list[tuple[str, Path]] = []
        for base_name in ("lua", "plugin"):
            base = self.root / base_name
            if not base.exists() and not base.is_symlink():
                continue
            if base.is_symlink():
                self.fail(
                    "build_path_unsafe", f"runtime directory must not be a symlink: {base_name}"
                )
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(self.root).as_posix()
                if path.is_symlink():
                    self.fail("build_path_unsafe", f"refusing to package symlink: {rel}")
                if path.is_file():
                    try:
                        safe_join(self.root, rel)
                    except Exception as exc:
                        self.fail("build_path_unsafe", f"unsafe runtime path {rel}: {exc}")
                    files.append((rel, path))
        doc_dir = self.root / "doc"
        if doc_dir.is_dir() and not doc_dir.is_symlink():
            for path in sorted(doc_dir.glob("*.txt")):
                rel = path.relative_to(self.root).as_posix()
                if path.is_symlink():
                    self.fail("build_path_unsafe", f"refusing to package symlink: {rel}")
                if path.is_file():
                    files.append((rel, path))
        for name in ("README.md", "LICENSE", "LICENSE.md", "LICENSE.txt"):
            path = self.root / name
            if path.is_symlink():
                self.fail("build_path_unsafe", f"refusing to package symlink: {name}")
            if path.is_file():
                files.append((name, path))
        unique: dict[str, Path] = {}
        for rel, path in files:
            unique.setdefault(rel, path)
        return sorted(unique.items())

    def _validate_runtime_tree(self) -> None:
        files = self._runtime_files()
        lua_files = [rel for rel, _ in files if rel.startswith("lua/")]
        if not lua_files:
            self.fail("build_validation", "no lua/**/*.lua files found")
        listed = set(self.modules.values())
        unlisted = sorted(set(lua_files) - listed)
        if unlisted:
            self.add_warning(
                "unlisted_lua_module",
                "Lua files not listed in [build.modules] will not be installed by the "
                "rockspec: " + ", ".join(unlisted),
            )
        self.runtime_files = files

    def _validate_lua_syntax(self) -> None:
        if not self.config.tools.nvim:
            raise EnvironmentProblemError(
                "nvim is required for build syntax validation",
                code="nvim_missing",
                hint="Install Neovim >= 0.10 or set NVIM_FORGE_NVIM.",
            )
        probe_env = minimal_env(self.config.env)
        adapter = NeovimAdapter(self.config.tools.nvim, env=probe_env)
        if not adapter.is_available():
            raise EnvironmentProblemError("nvim executable not found", code="nvim_missing")
        lua_files = sorted(p for p in (self.root / "lua").rglob("*.lua") if p.is_file())
        syntax = adapter.check_lua_syntax(lua_files, env=probe_env)
        if not syntax.ok:
            self.stage("validate", "failed", detail="Lua syntax validation failed")
            self.fail("build_validation", f"Lua syntax validation failed: {syntax.summary()}")

    def _sandbox(self) -> None:
        if self.isolated is None:
            self.isolated = create_isolated_env(self.root, base_env=self.config.env, keep=False)
            self.lux_env = LuxAdapter.sandbox_env(self.isolated.root, base=self.config.env)

    def run_sync_stage(self) -> None:
        if not self.run_sync:
            self.stage("sync", "skipped", reason="not requested (use --sync)")
            return
        if not self.config.tools.lx:
            raise EnvironmentProblemError(
                "lx is required for --sync",
                code="lx_missing",
                hint="Install Lux or set NVIM_FORGE_LX.",
            )
        self._sandbox()
        adapter = LuxAdapter(self.config.tools.lx, env=self.lux_env, timeout=600.0)
        if not adapter.is_available():
            raise EnvironmentProblemError("lx executable not found", code="lx_missing")
        sync = adapter.sync(self.root, lua_version=self.lua_version)
        if not sync.ok:
            self.stage("sync", "failed", detail=sync.summary())
            self.fail("lux_sync_failed", f"lx sync failed: {sync.summary()}")
        self.stage("sync", "passed", lua_version=self.lua_version)

    def run_tests_stage(self) -> None:
        if not self.run_tests:
            self.stage("tests", "skipped", reason="not requested (use --tests)")
            return
        result = run_test(self.config, suite="all")
        data = result.data or {}
        summary = {
            "state": data.get("state"),
            "counts": data.get("counts"),
        }
        if not result.ok:
            self.stage("tests", "failed", detail=result.message, **summary)
            self.problems.append(result.message or "tests failed")
            for diagnostic in result.diagnostics:
                self.diagnostics.append((diagnostic.level, diagnostic.code, diagnostic.message))
            raise _BuildStop(
                "tests_failed",
                result.message or "project tests failed",
                exit_code=result.exit_code,
            )
        self.stage("tests", "passed", **summary)

    def run_check_stage(self) -> None:
        if not self.run_check:
            self.stage("check", "skipped", reason="not requested (use --check)")
            return
        result = run_check(self.config)
        data = result.data or {}
        summary = {"counts": data.get("counts")}
        if not result.ok:
            self.stage("check", "failed", detail=result.message, **summary)
            self.problems.append(result.message or "check failed")
            for diagnostic in result.diagnostics:
                self.diagnostics.append((diagnostic.level, diagnostic.code, diagnostic.message))
            raise _BuildStop(
                "check_failed",
                result.message or "project check failed",
                exit_code=result.exit_code or EXIT_BUILD,
            )
        self.stage("check", "passed", **summary)

    def _resolve_tag(self) -> None:
        git = self.config.tools.git
        if not git:
            raise EnvironmentProblemError(
                "git is required to generate a rockspec with a source tag",
                code="git_missing",
                hint="Install Git or set NVIM_FORGE_GIT.",
            )
        probe_env = minimal_env(self.config.env)
        adapter = GitAdapter(git, env=probe_env)
        if not adapter.is_available():
            raise EnvironmentProblemError("git executable not found", code="git_missing")
        if not adapter.is_repo(self.root):
            self.stage("source_tag", "failed", detail="not a git repository")
            self.fail(
                "source_tag_missing",
                "project is not a git repository; initialize Git and tag a release first",
            )
        if adapter.is_work_tree_dirty(self.root):
            self.add_warning(
                "git_work_tree_dirty",
                "git work tree has uncommitted changes; the release artifact is built from "
                "the current working tree, not exactly the tagged commit",
            )
        candidates = release_tag_candidates(self.version)
        for candidate in candidates:
            if adapter.tag_exists(self.root, candidate):
                tag_commit = adapter.tag_commit(self.root, candidate, env=probe_env)
                head = adapter.rev_parse(self.root, env=probe_env)
                if tag_commit is None or head is None:
                    self.stage(
                        "source_tag",
                        "failed",
                        detail=f"cannot resolve commit for tag {candidate}",
                    )
                    self.fail(
                        "source_tag_unresolved",
                        f"cannot resolve the commit for git tag {candidate}",
                    )
                if tag_commit != head:
                    self.stage(
                        "source_tag",
                        "failed",
                        detail=f"{candidate} points at {tag_commit[:12]}, HEAD is {head[:12]}",
                    )
                    self.fail(
                        "source_tag_mismatch",
                        f"git tag {candidate} points at {tag_commit[:12]} but HEAD is "
                        f"{head[:12]}; check out the tagged commit or create a tag at HEAD",
                    )
                self.tag = candidate
                self.commit_sha = tag_commit
                self.stage("source_tag", "passed", tag=candidate, commit=tag_commit)
                return
        self.stage("source_tag", "failed", detail=f"no v{self.version} or {self.version} tag")
        self.fail(
            "source_tag_missing",
            f"git tag for release {self.version} not found "
            f"(expected v{self.version} or {self.version}); create it with "
            f"`git tag v{self.version}`",
        )

    def generate_rockspec(self) -> bytes:
        self._resolve_tag()
        if not self.config.tools.lx:
            raise EnvironmentProblemError(
                "lx is required to generate a rockspec",
                code="lx_missing",
                hint="Install Lux or set NVIM_FORGE_LX.",
            )
        self._sandbox()
        adapter = LuxAdapter(self.config.tools.lx, env=self.lux_env, timeout=120.0)
        if not adapter.is_available():
            raise EnvironmentProblemError("lx executable not found", code="lx_missing")
        assert self.package is not None
        assert self.version is not None
        rockspec_name = f"{self.package}-{self.version}-1.rockspec"
        root_rockspec = self.root / rockspec_name
        if root_rockspec.is_symlink():
            self.fail("build_path_unsafe", f"refusing to overwrite symlink: {rockspec_name}")
        if root_rockspec.exists():
            self.preexisting_rockspec_existed = True
            self.preexisting_rockspec = root_rockspec.read_bytes()

        self.rockspec_touched = True
        generated = adapter.generate_rockspec(
            self.root, version=self.version, lua_version=self.lua_version
        )
        if not generated.ok:
            self.stage("rockspec", "failed", detail=generated.summary())
            self.fail(
                "rockspec_generation_failed",
                f"lx generate-rockspec failed: {generated.summary()}",
            )
        if not root_rockspec.is_file() or root_rockspec.is_symlink():
            self.stage("rockspec", "failed", detail=f"{rockspec_name} was not created")
            self.fail(
                "rockspec_generation_failed",
                f"lx did not produce the expected rockspec {rockspec_name}",
            )
        raw_text = root_rockspec.read_text(encoding="utf-8")
        normalized = _normalize_rockspec(raw_text)
        data = normalized.encode("utf-8")
        if self.preexisting_rockspec_existed:
            if self.preexisting_rockspec == data:
                if raw_text != normalized:
                    root_rockspec.write_bytes(data)
            else:
                root_rockspec.write_bytes(self.preexisting_rockspec or b"")
                self.add_warning(
                    "existing_rockspec_preserved",
                    f"kept existing {rockspec_name} in the project root; dist/ will "
                    "contain the freshly generated rockspec",
                )
        else:
            root_rockspec.write_bytes(data)
        self._validate_rockspec(normalized)
        self.stage("rockspec", "passed", file=rockspec_name)
        return data

    def _restore_preexisting_rockspec(self) -> None:
        assert self.package is not None and self.version is not None
        root_rockspec = self.root / f"{self.package}-{self.version}-1.rockspec"
        if self.preexisting_rockspec_existed and self.preexisting_rockspec is not None:
            if root_rockspec.exists() and root_rockspec.read_bytes() != self.preexisting_rockspec:
                root_rockspec.write_bytes(self.preexisting_rockspec)
        elif root_rockspec.exists() and not self.preexisting_rockspec_existed:
            root_rockspec.unlink()

    def _validate_rockspec(self, text: str) -> None:
        assert self.package is not None and self.version is not None and self.tag is not None
        problems: list[str] = []
        if 'rockspec_format = "3.1"' not in text:
            problems.append("rockspec_format is not 3.1")
        if f'package = "{self.package}"' not in text:
            problems.append(f"package name does not match {self.package!r}")
        if f'version = "{self.version}-1"' not in text:
            problems.append(f"version does not match {self.version}-1")
        if "$(REF)" in text:
            problems.append("source URL still contains unresolved $(REF)")
        tag_markers = (f"/tags/{self.tag}.tar.gz", f'tag = "{self.tag}"')
        if not any(marker in text for marker in tag_markers):
            problems.append(f"source tag {self.tag!r} is not present in the rockspec source")
        if "OWNER" in text:
            self.add_warning(
                "source_owner_placeholder",
                "rockspec source URL still contains the OWNER placeholder; replace it before "
                "publishing to LuaRocks",
            )
        modules_block = re.search(r"modules\s*=\s*\{(.*?)\}", text, re.S)
        if not modules_block:
            problems.append("build.modules block is missing")
        else:
            for rel_path in sorted(set(self.modules.values())):
                if f'"{rel_path}"' not in modules_block.group(1):
                    problems.append(f"rock spec modules do not install {rel_path}")
        dependencies_match = re.search(r"\ndependencies\s*=\s*\{(.*?)\}", text, re.S)
        deps_block = dependencies_match.group(1) if dependencies_match else ""
        for name in self.runtime_rocks:
            if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", deps_block):
                problems.append(
                    f"runtime dependency {name!r} is missing from rockspec dependencies"
                )
        for name in self.test_dependency_names:
            if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", deps_block):
                problems.append(f"test dependency {name!r} leaked into rockspec dependencies")
        if problems:
            self.stage("rockspec", "failed", detail="; ".join(problems))
            self.fail("rockspec_validation_failed", "; ".join(problems))

    @staticmethod
    def _source_epoch() -> int:
        raw = os.environ.get("SOURCE_DATE_EPOCH", "")
        if raw.isdigit():
            return int(raw)
        return DEFAULT_SOURCE_MTIME

    def build_source_archive(self) -> bytes:
        if not hasattr(self, "runtime_files"):
            self._validate_runtime_tree()
        epoch = self._source_epoch()
        raw = io.BytesIO()
        with (
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
            tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as archive,
        ):
            for rel, path in self.runtime_files:
                payload = path.read_bytes()
                info = tarfile.TarInfo(rel)
                info.size = len(payload)
                info.mtime = epoch
                info.mode = 0o644
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                archive.addfile(info, io.BytesIO(payload))
        data = raw.getvalue()
        self.stage(
            "source_archive",
            "passed",
            files=len(self.runtime_files),
        )
        return data

    def verify_local_install(self, rockspec_bytes: bytes, source_bytes: bytes) -> None:
        if not self.verify_install:
            self.stage("verify_install", "skipped", reason="not requested (use --verify-install)")
            return
        if not self.publishable:
            self.stage(
                "verify_install",
                "skipped",
                reason="project has non-LuaRocks runtime dependencies",
            )
            self.add_warning(
                "verify_install_skipped",
                "rockspec install verification skipped for a Git-only project; "
                "use Git/pack installation instead",
            )
            return
        if not self.config.tools.lx:
            raise EnvironmentProblemError(
                "lx is required for --verify-install",
                code="lx_missing",
                hint="Install Lux or set NVIM_FORGE_LX.",
            )
        self._sandbox()
        assert self.package is not None and self.version is not None
        verify_dir = self.isolated.root / "verify-install"
        verify_dir.mkdir(parents=True, exist_ok=True)
        source_path = verify_dir / f"{self.package}-{self.version}.tar.gz"
        source_path.write_bytes(source_bytes)
        text = rockspec_bytes.decode("utf-8")
        uri = source_path.resolve().as_uri()
        pattern = re.compile(r'(source\s*=\s*\{.*?\burl\s*=\s*")([^"]+)(")', re.S)
        localized, count = pattern.subn(lambda m: m.group(1) + uri + m.group(3), text, count=1)
        if count != 1:
            self.stage("verify_install", "failed", detail="could not localize source URL")
            self.fail(
                "rockspec_validation_failed",
                "could not locate source.url in the rockspec for local installation",
            )
        local_rockspec = verify_dir / f"{self.package}-{self.version}-1.rockspec"
        local_rockspec.write_text(localized, encoding="utf-8")
        tree = verify_dir / "tree"
        adapter = LuxAdapter(self.config.tools.lx, env=self.lux_env, timeout=240.0)
        if not adapter.is_available():
            raise EnvironmentProblemError("lx executable not found", code="lx_missing")
        install = adapter.install_rockspec(
            local_rockspec,
            lua_version=self.lua_version,
            tree=tree,
            cwd=verify_dir,
        )
        if not install.ok:
            self.stage("verify_install", "failed", detail=install.summary())
            self.fail(
                "rockspec_install_failed",
                f"local rockspec installation failed: {install.summary()}",
            )
        lua_path = adapter.path_lua(
            self.root,
            lua_version=self.lua_version,
            tree=tree,
            env=self.lux_env,
        )
        if not lua_path:
            self.stage("verify_install", "failed", detail="lx path lua returned empty")
            self.fail("rockspec_install_failed", "could not resolve installed rock Lua path")
        module = self._entry_module()
        if not self.config.tools.nvim:
            raise EnvironmentProblemError("nvim executable not found", code="nvim_missing")
        script = verify_dir / "consumer.lua"
        script.write_text(
            "-- Consumer check in an independent Neovim process using only the Lux tree.\n"
            f"package.path = {json.dumps(lua_path)} .. ';' .. package.path\n"
            f"local ok, mod = pcall(require, {json.dumps(module)})\n"
            "if not ok then\n"
            '  io.stderr:write("require failed: " .. tostring(mod) .. "\\n")\n'
            "  os.exit(1)\n"
            "end\n"
            f'io.stdout:write("rockspec-consumer: ok ({module} = " .. type(mod) .. ")\\n")\n',
            encoding="utf-8",
        )
        consumer = CommandRunner().run(
            [
                self.config.tools.nvim,
                "--headless",
                "-u",
                "NONE",
                "-i",
                "NONE",
                "-l",
                str(script),
            ],
            cwd=verify_dir,
            env=minimal_env(self.config.env),
            timeout=60,
        )
        if not consumer.ok or "rockspec-consumer: ok" not in consumer.stdout:
            self.stage("verify_install", "failed", detail=consumer.summary())
            self.fail(
                "rockspec_consumer_failed",
                f"independent Neovim consumer failed to require {module!r}: {consumer.summary()}",
            )
        self.stage("verify_install", "passed", module=module)

    def _entry_module(self) -> str:
        for name, rel_path in self.modules.items():
            if rel_path.endswith("/init.lua"):
                return name
        return sorted(self.modules)[0]

    def write_dist(
        self,
        rockspec_bytes: bytes,
        source_bytes: bytes,
    ) -> None:
        assert self.package is not None and self.version is not None
        dist = self.root / "dist"
        if os.path.lexists(dist):
            if dist.is_symlink():
                self.fail("build_path_unsafe", "dist must not be a symlink")
            if not dist.is_dir():
                self.fail("build_path_unsafe", "dist exists and is not a directory")
        rockspec_name = f"{self.package}-{self.version}-1.rockspec"
        source_name = f"{self.package}-{self.version}.tar.gz"
        payloads: list[tuple[str, str, bytes]] = [
            (rockspec_name, "luarocks-rockspec", rockspec_bytes),
            (source_name, "source-archive", source_bytes),
        ]
        artifact_entries: list[dict[str, Any]] = []
        for name, purpose, payload in payloads:
            artifact_entries.append(
                {
                    "name": name,
                    "version": self.version,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "size": len(payload),
                    "purpose": purpose,
                    "path": f"dist/{name}",
                    "publishable": self.publishable if purpose == "luarocks-rockspec" else True,
                }
            )
        manifest_doc = {
            "schema_version": ARTIFACT_MANIFEST_SCHEMA,
            "generator": f"nvim-forge {__version__}",
            "package": self.package,
            "project_name": self.root.name,
            "version": self.version,
            "rock_version": self.rock_version,
            "lua_version": self.lua_version,
            "luarocks_publishable": self.publishable,
            "restrictions": list(self.restrictions),
            "artifacts": artifact_entries,
        }
        manifest_bytes = (json.dumps(manifest_doc, indent=2, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )

        conflicts: list[str] = []
        operations: list[tuple[Path, bytes, bool]] = []
        for name, _purpose, payload in payloads:
            target = dist / name
            if os.path.lexists(target):
                if target.is_symlink() or not target.is_file():
                    self.fail("build_path_unsafe", f"refusing to replace non-file: dist/{name}")
                existing = target.read_bytes()
                if existing == payload:
                    operations.append((target, payload, False))
                elif self.force:
                    operations.append((target, payload, True))
                else:
                    conflicts.append(f"dist/{name}")
            else:
                operations.append((target, payload, True))
        manifest_target = dist / "manifest.json"
        manifest_existing: bytes | None = None
        if os.path.lexists(manifest_target):
            if manifest_target.is_symlink() or not manifest_target.is_file():
                self.fail(
                    "build_path_unsafe",
                    "refusing to replace non-file: dist/manifest.json",
                )
            manifest_existing = manifest_target.read_bytes()
            if manifest_existing != manifest_bytes:
                valid_manifest = False
                try:
                    parsed = json.loads(manifest_existing.decode("utf-8"))
                    valid_manifest = (
                        isinstance(parsed, dict)
                        and parsed.get("schema_version") == ARTIFACT_MANIFEST_SCHEMA
                    )
                except (UnicodeDecodeError, json.JSONDecodeError):
                    valid_manifest = False
                if not valid_manifest and not self.force:
                    self.fail(
                        "artifact_conflict",
                        "dist/manifest.json exists and was not created by nvim-forge; "
                        "pass --force to overwrite it",
                    )
                if valid_manifest and not self.force:
                    conflicts.append("dist/manifest.json")
                else:
                    operations.append((manifest_target, manifest_bytes, True))
        elif manifest_existing is None:
            operations.append((manifest_target, manifest_bytes, True))
        if conflicts:
            self.stage("artifacts", "failed", detail="existing artifacts differ")
            self.fail(
                "artifact_conflict",
                "refusing to overwrite existing build artifacts without --force: "
                + ", ".join(sorted(conflicts)),
            )
        dist_existed = dist.exists()
        dist.mkdir(parents=True, exist_ok=True)
        pending: list[tuple[Path, bytes, bytes | None, Path]] = []
        committed: list[tuple[Path, bytes, bool, bytes | None]] = []
        try:
            # Prepare and validate every replacement temp file before touching dist/.
            for target, payload, should_write in operations:
                if not should_write:
                    continue
                fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.tmp-", dir=str(dist))
                temp = Path(temp_name)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(payload)
                        handle.flush()
                        os.fsync(handle.fileno())
                except BaseException:
                    temp.unlink(missing_ok=True)
                    raise
                backup = target.read_bytes() if os.path.lexists(target) else None
                pending.append((target, payload, backup, temp))
            for target, payload, backup, temp in pending:
                existed = backup is not None
                os.replace(temp, target)
                committed.append((target, payload, existed, backup))
        except Exception as exc:
            for target, payload, existed, backup in reversed(committed):
                try:
                    if target.is_symlink() or not target.is_file():
                        continue
                    if hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(
                        payload
                    ).hexdigest():
                        continue
                    if existed and backup is not None:
                        atomic_write_bytes(target, backup, overwrite=True)
                    else:
                        target.unlink(missing_ok=True)
                except OSError:
                    continue
            for _target, _payload, _backup, temp in pending:
                temp.unlink(missing_ok=True)
            if not dist_existed and dist.is_dir():
                with contextlib.suppress(OSError):
                    dist.rmdir()
            if isinstance(exc, _BuildStop):
                raise
            self.stage("artifacts", "failed", detail=f"artifact write failed: {exc}")
            self.fail("artifact_write_failed", f"failed to write build artifacts: {exc}")
        finally:
            for _target, _payload, _backup, temp in pending:
                temp.unlink(missing_ok=True)
        self.artifacts = artifact_entries
        self.state["manifest_path"] = "dist/manifest.json"
        self.state["manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
        self.stage("artifacts", "passed", count=len(artifact_entries))

    # -- orchestration ---------------------------------------------------

    def execute(self) -> Result[dict[str, Any]]:
        try:
            self.load_manifest()
            self.run_sync_stage()
            self.run_tests_stage()
            self.run_check_stage()
            try:
                rockspec_bytes = self.generate_rockspec()
                source_bytes = self.build_source_archive()
                self.verify_local_install(rockspec_bytes, source_bytes)
                self.write_dist(rockspec_bytes, source_bytes)
            except Exception:
                if self.rockspec_touched:
                    self._restore_preexisting_rockspec()
                raise
            manifest_sha = str(self.state.get("manifest_sha256") or "")
            message = (
                f"build: produced {len(self.artifacts)} artifact(s) for "
                f"{self.package} {self.version} in dist/ "
                f"(manifest sha256 {manifest_sha[:12]}…)"
            )
            if not self.publishable:
                message += " — Git-only distribution (not LuaRocks publishable)"
            return self.finish(EXIT_OK, message)
        except _BuildStop as exc:
            return self.finish(exc.exit_code, f"build: {exc.message}")
        finally:
            if self.isolated is not None:
                self.isolated.cleanup()


def _normalize_rockspec(text: str) -> str:
    """Sort generated module entries so repeated builds are byte-deterministic.

    Lux emits builtin module tables in hash-map order, which changes between
    runs; Lua table ordering is not semantically significant.
    """
    pattern = re.compile(r"(modules\s*=\s*\{\n)(.*?)(\n\t\},)", re.S)

    def sort_modules(match: re.Match[str]) -> str:
        lines = [line for line in match.group(2).splitlines() if line.strip()]
        if any(line.rstrip().endswith(("{", "}")) for line in lines):
            return match.group(0)
        return match.group(1) + "\n".join(sorted(lines)) + match.group(3)

    return pattern.sub(sort_modules, text, count=1)


def _project_root(config: AppConfig) -> Path:
    try:
        return find_project_root(config.cwd)
    except ValueError as exc:
        raise UsageError(str(exc), hint="Run this command from the plugin project root.") from exc


def run_build(
    config: AppConfig,
    *,
    version: str | None = None,
    lua_version: str = "5.1",
    run_sync: bool = False,
    run_tests: bool = False,
    run_check: bool = False,
    verify_install: bool = False,
    force: bool = False,
) -> Result[dict[str, Any]]:
    """Validate project readiness and produce release artifacts in dist/.

    Optional stages (`--sync`, `--tests`, `--check`, `--verify-install`) are
    explicit; the default path performs static validation, rockspec generation
    and a deterministic source archive without touching the network.
    """
    if lua_version not in LUA_VERSIONS:
        raise UsageError(
            f"unsupported Lua version: {lua_version!r}",
            hint=f"Supported Lua versions: {', '.join(sorted(LUA_VERSIONS))}",
        )
    if version is not None and not VERSION_RE.fullmatch(version):
        raise UsageError(
            f"invalid release version: {version!r}",
            hint="Use a concrete release version such as 0.1.0.",
        )
    root = _project_root(config)
    run = _BuildRun(
        config=config,
        root=root,
        requested_version=version,
        lua_version=lua_version,
        run_sync=run_sync,
        run_tests=run_tests,
        run_check=run_check,
        verify_install=verify_install,
        force=force,
    )
    return run.execute()


def load_artifacts_manifest(project_root: Path) -> dict[str, Any] | None:
    """Load dist/manifest.json when valid, returning None when missing/invalid."""
    path = project_root / "dist" / "manifest.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("schema_version") != ARTIFACT_MANIFEST_SCHEMA:
        return None
    return data
