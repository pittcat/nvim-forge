from __future__ import annotations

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
