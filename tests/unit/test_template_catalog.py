from __future__ import annotations

import json

import pytest

from nvim_forge.errors import TemplateError
from nvim_forge.scaffolding.manifest import list_templates, load_template
from nvim_forge.scaffolding.naming import normalize_names
from nvim_forge.scaffolding.render import render_project
from nvim_forge.workflows.scaffold import run_templates

TEMPLATE_IDS = ["basic", "library", "tui", "agent", "rpc"]
SORTED_TEMPLATE_IDS = sorted(TEMPLATE_IDS)


def test_all_five_templates_are_packaged_with_metadata() -> None:
    templates = list_templates()
    assert [item.id for item in templates] == SORTED_TEMPLATE_IDS
    for manifest in templates:
        public = manifest.to_public_dict()
        assert public["schema_version"] == "1"
        assert public["description"]
        assert public["min_nvim"]
        assert public["lua"] == ">=5.1"
        assert public["capabilities"]
        assert isinstance(public["features"], dict) and public["features"]
        assert public["files"]
        assert public["rules"]
        assert ".mcp.json" in public["mcp_files"]
        assert ".codex/config.toml" in public["mcp_files"]
        assert ".agents/skills" in public["mcp_skill_dirs"]
        assert ".claude/skills" in public["mcp_skill_dirs"]


def test_template_feature_support_is_queryable() -> None:
    result = run_templates()
    assert result.data is not None
    templates = {item["id"]: item for item in result.data["templates"]}
    assert set(templates) == set(TEMPLATE_IDS)
    assert templates["basic"]["features"]["command"] is True
    assert templates["basic"]["features"]["runtime_dependencies"] == []

    assert templates["library"]["features"]["plugin_entry"] is False
    assert templates["library"]["features"]["pure_lua"] is True
    assert templates["library"]["requirements"]["runtime_lua_dependencies"] == []

    assert templates["tui"]["features"]["tui"] is True
    assert templates["tui"]["features"]["ui_framework"] == "morph.nvim"
    assert templates["tui"]["features"]["consumer_install"] == ["git-only"]
    assert templates["tui"]["features"]["luarocks_publishable"] is False
    deps = templates["tui"]["requirements"]["runtime_lua_dependencies"]
    assert deps == [
        {
            "name": "morph-nvim",
            "git": "github:jrop/morph.nvim",
            "version": "v0.2.4",
            "license": "MIT",
        }
    ]

    assert templates["agent"]["features"]["streaming"] is True
    assert templates["agent"]["features"]["transports"] == ["fixture", "cli"]
    assert templates["agent"]["features"]["runtime_dependencies"] == []

    assert templates["rpc"]["features"]["jsonrpc"] is True
    assert templates["rpc"]["features"]["transport"] == "stdio"
    assert templates["rpc"]["features"]["network_ports"] is False
    assert templates["rpc"]["features"]["runtime_dependencies"] == []
    assert templates["rpc"]["requirements"]["runtime_lua_dependencies"] == []


@pytest.mark.parametrize("template_id", TEMPLATE_IDS)
def test_template_renders_consistent_project_for_each_name(template_id: str) -> None:
    manifest = load_template(template_id)
    for name in ("awesome.nvim", "My-Plugin", "foo_bar"):
        names = normalize_names(name)
        rendered = render_project(manifest, names)
        by_path = {item.path: item.content for item in rendered.files}
        assert f"lua/{names.namespace}/init.lua" in by_path
        assert "AGENTS.md" in by_path and by_path["AGENTS.md"] == by_path["CLAUDE.md"]
        assert f"doc/{names.namespace}.txt" in by_path
        assert "README.md" in by_path
        assert "scripts/test.lua" in by_path
        assert "tests/minimal_init.lua" in by_path
        if manifest.features.get("plugin_entry", True):
            assert names.plugin_file in by_path
            assert names.command_name in by_path[names.plugin_file]
            assert names.command_name in by_path["AGENTS.md"]
        else:
            assert names.plugin_file not in by_path
        for rel in manifest.rules:
            assert rel in by_path, (template_id, name, rel)
            assert rel in by_path["AGENTS.md"], (template_id, name, rel)
        assert names.namespace in by_path["README.md"]
        for path, content in by_path.items():
            assert "{{" not in content and "{%" not in content and "{#" not in content, path
            assert content.endswith("\n"), path
            assert "\r" not in content, path


def test_library_template_has_no_plugin_entry_or_vim_dependency() -> None:
    manifest = load_template("library")
    names = normalize_names("calc.nvim")
    rendered = render_project(manifest, names)
    paths = {item.path for item in rendered.files}
    assert "plugin/calc.lua" not in paths
    init_lua = {item.path: item.content for item in rendered.files}["lua/calc/init.lua"]
    code = "\n".join(line for line in init_lua.splitlines() if not line.strip().startswith("--"))
    assert "vim." not in code
    assert 'require("vim' not in code


def test_manifest_sources_all_exist_and_invalid_render_fails(monkeypatch) -> None:
    for template_id in TEMPLATE_IDS:
        manifest = load_template(template_id)
        rendered = render_project(manifest, normalize_names("check.nvim"))
        assert rendered.files
    from nvim_forge.scaffolding import render as render_mod

    original = render_mod.read_template_source

    def broken(template_id: str, source: str) -> str:
        if template_id == "rpc" and source.endswith("lua_init.lua.j2"):
            return "return {{ missing_in_rpc }}"
        return original(template_id, source)

    manifest = load_template("rpc")
    monkeypatch.setattr(render_mod, "read_template_source", broken)
    with pytest.raises(TemplateError, match="missing_in_rpc"):
        render_project(manifest, normalize_names("check.nvim"))


def test_manifest_public_json_serializable() -> None:
    result = run_templates()
    payload = json.dumps(result.data, ensure_ascii=False)
    assert len(payload) > 100


def test_readmes_document_native_release_steps_without_forge() -> None:
    for template_id in TEMPLATE_IDS:
        manifest = load_template(template_id)
        rendered = render_project(manifest, normalize_names(f"demo-{template_id}.nvim"))
        text = {item.path: item.content for item in rendered.files}["README.md"]
        assert "generate-rockspec" in text
        assert "lsx " not in text
        assert "git tag" in text
        if template_id == "tui":
            assert "Git-only" in text
            assert "LuaRocks" in text
            assert "lx install-rockspec" not in text
        else:
            assert "lx install-rockspec" in text


@pytest.mark.parametrize("template_id", TEMPLATE_IDS)
def test_generated_docs_cover_help_tags_root_rockspec_and_delivery_eligibility(
    template_id: str,
) -> None:
    manifest = load_template(template_id)
    rendered = render_project(manifest, normalize_names(f"delivery-{template_id}.nvim"))
    files = {item.path: item.content for item in rendered.files}
    readme = " ".join(files["README.md"].split())
    agents = " ".join(files["AGENTS.md"].split())

    for text in (readme, agents):
        assert "doc/tags" in text
        assert "helptags_missing" in text and "helptags_outdated" in text
        assert "nvim-forge docs" in text and "docs --check" in text
        assert "existing_rockspec_preserved" in text
        assert "dist/" in text
        assert "isolated copy" in text
        assert "batch-delete" in text or "batch delete" in text
        assert "*.rockspec" in text
        assert "verify_install_skipped" in text
        assert "luarocks_publishable: false" in text
        assert "source_owner_placeholder" in text
        assert "OWNER" in text
        assert "does not lift" in text
    if template_id == "tui":
        assert "morph.nvim" in readme and "v0.2.4" in readme
        assert "publish_restricted" in readme
        assert "not a passed installation check" in readme
    else:
        assert "LuaRocks-capable" in readme
        assert "executes a real local rockspec install check" in readme
