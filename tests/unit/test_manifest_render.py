from __future__ import annotations

import re
from pathlib import Path

import pytest

from nvim_forge.errors import TemplateError, UsageError
from nvim_forge.scaffolding import manifest as manifest_mod
from nvim_forge.scaffolding import render as render_mod
from nvim_forge.scaffolding.manifest import TemplateFile, list_templates, load_template
from nvim_forge.scaffolding.naming import normalize_names
from nvim_forge.scaffolding.render import render_project


def test_list_templates_has_basic_manifest_contract() -> None:
    templates = list_templates()
    ids = [item.id for item in templates]
    assert "basic" in ids
    basic = load_template("basic")
    public = basic.to_public_dict()
    assert public["schema_version"] == "1"
    assert public["id"] == "basic"
    assert public["min_nvim"] == "0.10.0"
    assert public["lua"] == ">=5.1"
    assert public["entry_module"] == "{{ namespace }}"
    outputs = {item["output"] for item in public["files"]}
    required = {
        "lux.toml",
        ".gitignore",
        ".luarc.json",
        "stylua.toml",
        "selene.toml",
        "README.md",
        "AGENTS.md",
        "CLAUDE.md",
        "lua/{{ namespace }}/init.lua",
        "lua/{{ namespace }}/config.lua",
        "lua/{{ namespace }}/health.lua",
        "plugin/{{ namespace }}.lua",
        "tests/minimal_init.lua",
        "tests/smoke.lua",
        "scripts/dev.lua",
        "doc/{{ namespace }}.txt",
    }
    assert required <= outputs
    rules = {
        ".agents/rules/architecture.md",
        ".agents/rules/lua-style.md",
        ".agents/rules/neovim-api.md",
        ".agents/rules/dependencies.md",
        ".agents/rules/testing.md",
        ".agents/rules/debugging.md",
        ".agents/rules/interactive-testing.md",
    }
    assert rules <= outputs
    assert set(public["rules"]) == rules
    assert ".mcp.json" in public["mcp_files"]
    assert ".codex/config.toml" in public["mcp_files"]
    assert ".agents/skills" in public["mcp_skill_dirs"]
    assert ".claude/skills" in public["mcp_skill_dirs"]


def test_load_unknown_template_raises_usage_error() -> None:
    with pytest.raises(UsageError):
        load_template("does-not-exist")


def test_render_basic_project_variables_and_no_residue() -> None:
    manifest = load_template("basic")
    names = normalize_names("My-Plugin.nvim")
    rendered = render_project(manifest, names)
    by_path = {item.path: item.content for item in rendered.files}
    assert "lua/my_plugin/init.lua" in by_path
    assert "plugin/my_plugin.lua" in by_path
    assert "doc/my_plugin.txt" in by_path
    assert "scripts/verify.lua" in by_path
    assert "scripts/verify/managers.lua" in by_path
    assert "scripts/verify/feature.lua" in by_path
    assert by_path["AGENTS.md"] == by_path["CLAUDE.md"]
    for path, content in by_path.items():
        assert content.endswith("\n"), path
        assert "\r" not in content, path
        assert "{{" not in content and "{%" not in content and "{#" not in content, path
        assert str(Path.home()) not in content, path
    assert 'require("my_plugin.config")' in by_path["lua/my_plugin/init.lua"]
    assert 'nvim_create_user_command("MyPluginStatus"' in by_path["plugin/my_plugin.lua"]
    assert "my-plugin" in by_path["lux.toml"]
    assert "MyPluginStatus" in by_path["README.md"]
    assert len(by_path["tests/smoke.lua"]) > 500
    verify = by_path["scripts/verify.lua"]
    assert "nvim-forge.verify/v1" in by_path["scripts/verify/managers.lua"]
    assert 'template = "basic"' in verify
    assert 'namespace = "my_plugin"' in verify
    assert 'command_name = "MyPluginStatus"' in verify
    assert 'project_name = "My-Plugin.nvim"' in verify
    assert 'kind = "plugin"' in verify
    assert 'prefix = "verify-prefix"' in verify
    assert "nvim -l scripts/verify.lua" in verify
    feature = by_path["scripts/verify/feature.lua"]
    assert 'local namespace = "my_plugin"' in feature
    assert 'local command_name = "MyPluginStatus"' in feature
    assert 'name = "first_use"' in feature
    assert 'name = "health"' in feature
    manifest_dict = rendered.to_manifest_dict()
    assert manifest_dict["namespace"] == "my_plugin"
    assert manifest_dict["command_name"] == "MyPluginStatus"


def test_render_uses_strict_undefined(monkeypatch) -> None:
    manifest = load_template("basic")
    names = normalize_names("strict.nvim")
    original = manifest_mod.read_template_source
    calls = {"count": 0}

    def fake_reader(template_id: str, source: str) -> str:
        calls["count"] += 1
        if source == manifest.files[0].source:
            return "broken {{ missing_variable }}"
        return original(template_id, source)

    monkeypatch.setattr(render_mod, "read_template_source", fake_reader)
    with pytest.raises(TemplateError, match="missing_variable"):
        render_project(manifest, names)


def test_render_rejects_duplicate_outputs(monkeypatch) -> None:
    manifest = load_template("basic")
    names = normalize_names("dup.nvim")
    duplicate = TemplateFile(
        source=manifest.files[0].source,
        output=manifest.files[0].output,
        role="config",
    )
    mutated = manifest.__class__(
        schema_version=manifest.schema_version,
        id=manifest.id,
        description=manifest.description,
        min_nvim=manifest.min_nvim,
        lua_constraint=manifest.lua_constraint,
        entry_module=manifest.entry_module,
        capabilities=manifest.capabilities,
        requirements=manifest.requirements,
        files=(*manifest.files, duplicate),
        mcp_files=manifest.mcp_files,
        mcp_skill_dirs=manifest.mcp_skill_dirs,
        rules=manifest.rules,
        features=manifest.features,
        template_vars=manifest.template_vars,
    )
    with pytest.raises(TemplateError, match="duplicate"):
        render_project(mutated, names)


@pytest.mark.parametrize("template_id", ["basic", "library", "tui", "rpc", "agent"])
def test_debugging_rules_cover_mcp_trust_fallback_and_cleanup(template_id: str) -> None:
    manifest = load_template(template_id)
    rendered = render_project(manifest, normalize_names("debug-safety.nvim"))
    rules = {item.path: item.content for item in rendered.files}[".agents/rules/debugging.md"]
    compact = " ".join(rules.split())

    assert "## 3. MCP sandbox debugging" in rules
    assert "--no-mcp" in compact
    assert "native commands above are complete on their own" in compact
    assert "startup_timeout_ms" in compact and "ttl_ms" in compact
    assert "Do not omit a value (for example `ttl_ms`)" in compact
    assert "`create` may differ only in `action`" in compact
    assert "confirmation_required" in compact
    assert "Never retry blindly" in compact
    assert "never present a run against the control file" in compact
    assert "Project-locked suite" in compact
    assert "mini.nvim` v0.18.0" in compact
    assert "40384662369322a4f7dfa9323f91e8b0b17b33f0" in compact
    assert "runner_invalid" in compact
    assert "scripts/test.lua" in compact and "nvim-forge test" in compact
    assert "still means MCP suite verification is not verified" in compact
    assert "failing project test must remain a failure" in compact
    assert "cleanup.process_reaped" in compact and "cleanup.directory_removed" in compact
    assert "`list` can be empty" in compact
    assert "unknown experiment" in compact
    assert "private_root" in compact
    assert "same name or id" in compact
    assert "verify process identity" in compact
    assert "{{" not in rules and "{%" not in rules


def test_bundled_skill_docs_cover_mcp_fallback_and_trust() -> None:
    skill_root = Path(__file__).resolve().parents[2] / "skills" / "nvim-forge"
    skill_md = (skill_root / "SKILL.md").read_text(encoding="utf-8")
    mcp = (skill_root / "references" / "mcp-integration.md").read_text(encoding="utf-8")
    compact_skill = " ".join(skill_md.split())
    compact_mcp = " ".join(mcp.split())

    assert "--no-mcp" in compact_skill
    assert "startup_timeout_ms" in compact_skill and "ttl_ms" in compact_skill
    assert "confirmation_required" in compact_skill
    assert "runner_invalid" in compact_skill
    assert "cleanup.process_reaped" in compact_skill
    assert "Project-locked suite" in compact_mcp
    assert "v0.18.0" in compact_mcp
    assert "40384662369322a4f7dfa9323f91e8b0b17b33f0" in compact_mcp
    assert "runner_invalid" in compact_mcp
    assert "still leaves MCP suite verification unverified" in compact_mcp
    assert "unknown experiment" in compact_mcp
    assert "same id/name" in compact_mcp


def test_bundled_skill_release_docs_cover_delivery_conventions() -> None:
    skill_root = Path(__file__).resolve().parents[2] / "skills" / "nvim-forge"
    development = (skill_root / "references" / "development.md").read_text(encoding="utf-8")
    templates = (skill_root / "references" / "templates.md").read_text(encoding="utf-8")
    release = (skill_root / "references" / "release.md").read_text(encoding="utf-8")
    release_doc = (skill_root.parents[1] / "docs" / "release.md").read_text(encoding="utf-8")
    compact_release_docs = " ".join(
        " ".join(text for text in (development, templates, release, release_doc)).split()
    )

    for needle in (
        "doc/tags",
        "helptags_missing",
        "helptags_outdated",
        "existing_rockspec_preserved",
        "verify_install_skipped",
        "publish_restricted",
        "source_owner_placeholder",
        "does not lift",
        "isolated copy",
        "batch-delete",
        "*.rockspec",
    ):
        assert needle in compact_release_docs, needle


@pytest.mark.parametrize("template_id", ["basic", "library", "tui", "rpc", "agent"])
def test_debugging_rules_cover_safe_headless_validation_entry(template_id: str) -> None:
    manifest = load_template(template_id)
    rendered = render_project(manifest, normalize_names("debug-safety.nvim"))
    rules = {item.path: item.content for item in rendered.files}[".agents/rules/debugging.md"]
    compact = " ".join(rules.split())

    assert "## 4. Safe headless validation scripts" in rules
    assert "cquit 1" in compact and "qa!" in compact
    assert "own process group" in compact
    assert "force-kill it after a bounded grace period" in compact
    assert "temp directory from this run remains" in compact
    assert "{{" not in rules and "{%" not in rules


def test_bundled_skill_testing_doc_covers_safe_headless_wrapper() -> None:
    skill_root = Path(__file__).resolve().parents[2] / "skills" / "nvim-forge"
    testing = (skill_root / "references" / "testing.md").read_text(encoding="utf-8")
    compact_testing = " ".join(testing.split())

    assert "cquit 1" in compact_testing
    assert "own process group" in compact_testing
    assert "force-kill" in compact_testing
    assert "temporary directory" in compact_testing


TEMPLATE_IDS = ["basic", "library", "tui", "agent", "rpc"]
SCENARIO_PATHS = {
    "tui": "tests/scenarios/panel.md",
    "agent": "tests/scenarios/stream.md",
}


@pytest.mark.parametrize("template_id", TEMPLATE_IDS)
def test_interactive_rule_entries_and_scenarios_are_wired(template_id: str) -> None:
    manifest = load_template(template_id)
    declared_rules = {
        item.output for item in manifest.files if item.output.startswith(".agents/rules/")
    }
    assert declared_rules == set(manifest.rules)
    assert ".agents/rules/interactive-testing.md" in manifest.rules

    for name in (f"Guide {template_id}.nvim".replace(" ", "-"), f"other_{template_id}_space"):
        names = normalize_names(name)
        rendered = render_project(manifest, names)
        files = {item.path: item.content for item in rendered.files}
        rule = files[".agents/rules/interactive-testing.md"]
        compact_rule = " ".join(rule.split())

        for needle in (
            "agent-tty skills get agent-tty",
            "agent-tty doctor --json",
            "AGENT_TTY_HOME",
            "result.ok",
            "result.timedOut",
            "Chromium",
            "actual key presses",
            "timeout",
            "hit-enter",
            "Lua callbacks",
            "unverified",
            "scripts/dev.lua",
            "user's working Neovim",
            "cleanup",
            "lux.toml",
            "separate rows or columns",
            "screenshot baselines",
        ):
            assert needle in compact_rule, (template_id, needle)

        agents = files["AGENTS.md"]
        assert agents == files["CLAUDE.md"]
        assert ".agents/rules/interactive-testing.md" in agents
        assert any(
            ".agents/rules/interactive-testing.md" in line and "|" in line
            for line in agents.splitlines()
        )
        assert ".agents/rules/interactive-testing.md" in files[".agents/rules/testing.md"]
        assert ".agents/rules/interactive-testing.md" in files[".agents/rules/debugging.md"]

        references = set(
            re.findall(
                r"`((?:\.agents/rules|tests/scenarios)/[^`]+\.md)`",
                "\n".join(
                    (
                        agents,
                        files[".agents/rules/testing.md"],
                        files[".agents/rules/debugging.md"],
                        rule,
                    )
                ),
            )
        )
        for ref in references:
            assert ref in files, (template_id, ref)

        scenario_paths = {path for path in files if path.startswith("tests/scenarios/")}
        expected_scenario = SCENARIO_PATHS.get(template_id)
        if expected_scenario is None:
            assert not scenario_paths
            for text in (
                agents,
                files[".agents/rules/testing.md"],
                files[".agents/rules/debugging.md"],
                rule,
            ):
                assert "tests/scenarios/" not in text
            continue

        assert scenario_paths == {expected_scenario}
        scenario = files[expected_scenario]
        assert names.command_name in scenario
        assert names.namespace in scenario
        assert set(re.findall(r":[A-Z][A-Za-z0-9_]*", scenario)) == {":" + names.command_name}
        for needle in (
            "agent-tty skills get agent-tty",
            "agent-tty doctor --json",
            "AGENT_TTY_HOME",
            "scripts/dev.lua",
            "--cols 100 --rows 30",
            "agent-tty destroy",
            "agent-tty list --json",
            "--timeout",
            ".agents/rules/interactive-testing.md",
        ):
            assert needle in scenario, (template_id, needle)
        if template_id == "tui":
            for needle in ("Count: 0", "Count: 1", "Parity: odd", "Parity: even", "focus-restored"):
                assert needle in scenario, needle
            assert "--cols 90 --rows 26" in scenario
        else:
            for needle in (
                "state: completed",
                "Deterministic fixture response",
                "state: streaming",
                "state: cancelled",
                "cancelled from UI",
                "delay_ms = 1500",
                "timeout_ms = 20000",
                "state: failed",
            ):
                assert needle in scenario, needle
        assert expected_scenario in agents


def test_bundled_skill_docs_cover_interactive_guidance() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    skill_root = repo_root / "skills" / "nvim-forge"
    skill_md = " ".join((skill_root / "SKILL.md").read_text(encoding="utf-8").split())
    testing = " ".join(
        (skill_root / "references" / "testing.md").read_text(encoding="utf-8").split()
    )
    layout = " ".join(
        (skill_root / "references" / "project-layout.md").read_text(encoding="utf-8").split()
    )
    templates_doc = " ".join(
        (repo_root / "docs" / "templates.md").read_text(encoding="utf-8").split()
    )

    for needle in (
        ".agents/rules/interactive-testing.md",
        "tests/scenarios/panel.md",
        "tests/scenarios/stream.md",
        "agent-tty skills get agent-tty",
        "agent-tty doctor --json",
        "never auto-install",
        "automatic upgrade",
    ):
        assert needle in skill_md, needle
    assert "included in generated projects" in skill_md

    for needle in (
        ".agents/rules/interactive-testing.md",
        "tests/scenarios/panel.md",
        "tests/scenarios/stream.md",
        "agent-tty skills get agent-tty",
        "agent-tty doctor --json",
        "result.ok",
        "result.timedOut",
        "Chromium",
        "AGENT_TTY_HOME",
        "lux.toml",
        "unverified",
        "separately",
    ):
        assert needle in testing, needle

    for needle in (
        "interactive-testing.md",
        "tests/scenarios/*.md",
        "agent-tty",
        "lux.toml",
        "automatic upgrade",
    ):
        assert needle in layout, needle

    for needle in (
        ".agents/rules/interactive-testing.md",
        "tests/scenarios/panel.md",
        "tests/scenarios/stream.md",
        "agent-tty skills get agent-tty",
        "agent-tty doctor --json",
        "result.ok",
        "result.timedOut",
        "Chromium",
        "unverified",
        "tests/scenarios/*.md",
        "automatic upgrade",
    ):
        assert needle in templates_doc, needle
