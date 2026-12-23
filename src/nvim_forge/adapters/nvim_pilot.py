"""nvim-pilot adapter: binary detection and embedded skills management."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nvim_forge.adapters.base import Adapter, CommandResult
from nvim_forge.adapters.runner import CommandRunner
from nvim_forge.adapters.versions import format_version, parse_version, version_at_least
from nvim_forge.config import ENV_NVIM_PILOT

TESTED_VERSION = (0, 8, 0)
MINIMUM_VERSION = (0, 8, 0)

# Verified against nvim-pilot 0.8.0-rc.1 `skills list`.
RESOURCE_REF_RE = re.compile(r"(?<![A-Za-z0-9_.-])((?:references|templates)/[A-Za-z0-9_.-]+)")
HELPER_FILE_RE = re.compile(r"`(lint_rules\.py|templates\.json)`")
EXPECTED_SKILLS: tuple[str, ...] = (
    "nvim-pilot",
    "nvim-context",
    "nvim-debug",
    "nvim-plugin-dev",
    "nvim-theme-dev",
    "nvim-config-fix",
    "nvim-lsp-debug",
    "nvim-performance",
    "generate-safe-nvim-lua",
    "rewrite-unsafe-nvim-lua",
)


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "description": self.description}


def required_skill_resources(skill_dir: Path) -> list[str]:
    """Return referenced resource files that must exist beside SKILL.md.

    The check follows references declared by the skill text so a same-version
    nvim-pilot update that adds more reference files continues to pass, while a
    missing SKILL.md or referenced resource fails validation.
    """
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file() or skill_md.is_symlink():
        return []
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    refs = set(RESOURCE_REF_RE.findall(text))
    refs.update(HELPER_FILE_RE.findall(text))
    return sorted(ref for ref in refs if ".." not in ref and not ref.startswith("/"))


@dataclass(frozen=True)
class SkillsInstallPlan:
    directory: str
    creates: tuple[str, ...] = field(default_factory=tuple)
    skips: tuple[str, ...] = field(default_factory=tuple)
    conflicts: tuple[str, ...] = field(default_factory=tuple)
    replaces: tuple[str, ...] = field(default_factory=tuple)
    returncode: int = 0
    stderr: str = ""
    raw_output: str = ""

    @property
    def complete(self) -> bool:
        return self.returncode == 0 and not self.creates and not self.conflicts

    def to_dict(self) -> dict[str, Any]:
        return {
            "directory": self.directory,
            "creates": list(self.creates),
            "skips": list(self.skips),
            "conflicts": list(self.conflicts),
            "replaces": list(self.replaces),
            "complete": self.complete,
            "returncode": self.returncode,
        }


def parse_skills_list(output: str) -> list[SkillEntry]:
    entries: list[SkillEntry] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or "\t" not in line:
            continue
        name, description = line.split("\t", 1)
        if name.strip():
            entries.append(SkillEntry(name=name.strip(), description=description.strip()))
    return entries


def parse_install_output(
    directory: str, output: str, returncode: int, stderr: str
) -> SkillsInstallPlan:
    creates: list[str] = []
    skips: list[str] = []
    conflicts: list[str] = []
    replaces: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        for prefix, bucket in (
            ("create", creates),
            ("skip", skips),
            ("conflict", conflicts),
            ("replace", replaces),
        ):
            if stripped.startswith(prefix + " "):
                path = stripped[len(prefix) :].strip()
                if path:
                    bucket.append(path)
                break
    return SkillsInstallPlan(
        directory=directory,
        creates=tuple(creates),
        skips=tuple(skips),
        conflicts=tuple(conflicts),
        replaces=tuple(replaces),
        returncode=returncode,
        stderr=stderr,
        raw_output=output,
    )


class NvimPilotAdapter(Adapter):
    name = "nvim-pilot"
    binary_name = "nvim-pilot"

    def __init__(
        self,
        executable: str | None = None,
        *,
        env: Mapping[str, str] | None = None,
        runner: CommandRunner | None = None,
        timeout: float = 120.0,
    ) -> None:
        self._explicit = executable
        self._env = dict(env) if env is not None else dict(os.environ)
        self.runner = runner or CommandRunner()
        self.timeout = timeout

    def resolved_executable(self) -> str | None:
        if self._explicit:
            return self._explicit
        override = self._env.get(ENV_NVIM_PILOT)
        if override:
            return override
        return shutil.which(self.binary_name, path=self._env.get("PATH", ""))

    def is_available(self) -> bool:
        executable = self.resolved_executable()
        if not executable:
            return False
        return self.runner.resolve(executable, env=self._env) is not None

    def executable_path(self) -> str | None:
        executable = self.resolved_executable()
        if not executable:
            return None
        return self.runner.resolve(executable, env=self._env)

    def _run(self, args: list[str], *, timeout: float | None = None) -> CommandResult:
        executable = self.resolved_executable()
        if not executable:
            return CommandResult(
                argv=(self.binary_name, *args),
                returncode=127,
                stderr="nvim-pilot executable not found in PATH",
                failure_kind="missing_executable",
            )
        return self.runner.run(
            [executable, *args],
            env=self._env,
            timeout=timeout if timeout is not None else self.timeout,
        )

    def version(self) -> str | None:
        result = self._run(["--version"], timeout=20)
        if not result.ok:
            return None
        text = (result.stdout or result.stderr).strip()
        return text.splitlines()[0].strip() if text else None

    def version_tuple(self) -> tuple[int, int, int] | None:
        raw = self.version()
        return parse_version(raw) if raw else None

    def compatibility(self) -> tuple[bool, str | None]:
        raw = self.version()
        if raw is None:
            return False, None
        parsed = parse_version(raw)
        if parsed is None:
            return False, "unparseable version"
        if not version_at_least(parsed, MINIMUM_VERSION):
            return (
                False,
                f"nvim-pilot {format_version(parsed)} is older than tested minimum "
                f"{format_version(MINIMUM_VERSION)}",
            )
        return True, None

    def skills_list(self) -> tuple[bool, list[SkillEntry], str]:
        result = self._run(["skills", "list"], timeout=30)
        if not result.ok:
            return False, [], result.summary()
        entries = parse_skills_list(result.stdout)
        if not entries:
            return False, [], "skills list returned no entries"
        return True, entries, ""

    def skills_supported(self) -> tuple[bool, str | None]:
        ok, entries, error = self.skills_list()
        if not ok:
            return False, error
        names = {entry.name for entry in entries}
        missing = [name for name in EXPECTED_SKILLS if name not in names]
        if missing:
            return False, f"skills list missing expected entries: {', '.join(missing)}"
        return True, None

    def install_skills(
        self,
        directory: str | os.PathLike[str],
        *,
        names: Sequence[str] | None = None,
        dry_run: bool = False,
        force: bool = False,
    ) -> CommandResult:
        args = ["skills", "install"]
        if names:
            args.extend(names)
        args.extend(["--dir", str(directory)])
        if dry_run:
            args.append("--dry-run")
        if force:
            args.append("--force")
        return self._run(args, timeout=120)

    def inspect_skills_dir(self, directory: str | os.PathLike[str]) -> SkillsInstallPlan:
        """Preview installing all skills into ``directory`` without writing."""
        result = self.install_skills(directory, dry_run=True)
        plan = parse_install_output(str(directory), result.stdout, result.returncode, result.stderr)
        if not result.ok and result.returncode not in (1,):
            # Missing executable / timeout / unexpected failure.
            plan = SkillsInstallPlan(
                directory=str(directory),
                returncode=result.returncode,
                stderr=result.stderr,
                raw_output=result.stdout,
            )
        return plan

    @staticmethod
    def static_check_skills_dir(directory: Path) -> dict[str, Any]:
        """Static completeness check used when nvim-pilot is unavailable."""
        missing_dirs: list[str] = []
        missing_skill_md: list[str] = []
        missing_resources: list[str] = []
        for name in EXPECTED_SKILLS:
            skill_dir = directory / name
            if not skill_dir.is_dir():
                missing_dirs.append(name)
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                missing_skill_md.append(name)
                continue
            for rel in required_skill_resources(skill_dir):
                resource = skill_dir / rel
                if not resource.is_file() or resource.is_symlink():
                    missing_resources.append(f"{name}/{rel}")
        return {
            "directory": str(directory),
            "exists": directory.is_dir(),
            "missing_skills": missing_dirs,
            "missing_skill_md": missing_skill_md,
            "missing_resources": sorted(missing_resources),
            "complete": (
                directory.is_dir()
                and not missing_dirs
                and not missing_skill_md
                and not missing_resources
            ),
        }
