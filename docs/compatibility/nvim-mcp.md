# nvim-mcp compatibility notes

Verified on 2026-12-17 against the actual `nvim-mcp` binary
**0.7.2** (`sha:"54b3df0fa360e2136af2084729ce6b6ede120f66"`).

Runtime dependency is only the executable. Forge never imports or references a
source checkout at runtime; a sibling `nvim-mcp` checkout was consulted only as
documentation to compare behavior.

## Verified CLI behavior

### `nvim-mcp skills list`
- Exit code 0.
- Tab-separated `<name>\t<description>` lines. Nine bundled skills:

| Skill | Purpose (from binary) |
|---|---|
| `nvim-mcp` | connect to verified Neovim instances, read/subscribe resources, opt-in edit hooks |
| `nvim-context` | live cursor/selection/unsaved context, locations without stealing focus |
| `nvim-debug` | diagnose editor behavior, Quickfix, review findings |
| `nvim-plugin-dev` | reproduce and verify a plugin fix in an isolated instance |
| `nvim-config-fix` | read-only config diagnosis and sandbox diff suggestion |
| `nvim-lsp-debug` | LSP attachment, jump, diagnostics, formatter, review publication |
| `nvim-performance` | startup/callback/Lua cost and plugin conflicts |
| `generate-safe-nvim-lua` | conservative template-first Lua for `exec_lua` |
| `rewrite-unsafe-nvim-lua` | rewrite unsafe/deprecated Neovim Lua |

### `nvim-mcp skills install --dir DIR [--dry-run] [--force] [NAME...]`
- `--dir` accepts paths with spaces and Unicode (tested with a directory name
  containing spaces and CJK characters).
- `--dry-run` prints `create <path>` lines and writes **nothing** (verified the
  target directory does not exist afterwards).
- Omitting `NAME` installs all 9 skills: **33 files** total, including
  `SKILL.md`, `references/*.md`, `templates/*.lua` for `nvim-plugin-dev`, and
  helper files for `generate-safe-nvim-lua` / `rewrite-unsafe-nvim-lua`.
- Shared references are expanded into each skill (e.g. `connection-safety.md`
  under `nvim-mcp`, `nvim-debug`, `nvim-plugin-dev` has identical content).
  The binary's expanded output differs from the sibling repository's
  `skills/shared` layout, so Forge must install via the binary, never by copying
  sibling files.
- Re-running install on an untouched directory is idempotent: exit 0 and
  `result: 0 created, 0 replaced, 33 skipped`.
- Conflicting content in a same-named file: exit code **1**, prints `conflict`
  lines, blocks the whole batch (`Error: conflicting files under ...`). Files
  with identical content are skipped; unrelated extra files are untouched.
- `--force` replaces only same-named regular files of the selected skills and
  preserves extra files (verified with an extra `notes.txt`).
- Installation failure/missing executable returns exit 127 from Forge's runner
  with structured `missing_executable` diagnostic.

## Client project configuration (Phase 02 verification)

Current client CLIs on the verification machine: `codex-cli 0.177.4`,
`Claude Code 2.1.351`. Official docs checked on 2026-12-17:
- Claude Code project scope uses `.mcp.json` with `mcpServers.<name>` object
  containing `type: "stdio"`, `command`, `args`, optional `env`. Project
  servers require user approval/trust in the client.
- Codex project config uses `.codex/config.toml` with
  `[mcp_servers.<name>]`, `command`, `args` (verified against
  developers.openai.com/codex config reference) and is subject to project trust.

`nvim-mcp setup` recommends stdio registration:

```json
{
  "mcpServers": {
    "nvim": {
      "type": "stdio",
      "command": "nvim-mcp",
      "args": ["--connect", "auto"]
    }
  }
}
```

```toml
[mcp_servers.nvim]
command = "nvim-mcp"
args = ["--connect", "auto"]
```

Forge writes only the PATH-relative command `nvim-mcp` (never personal absolute
paths or credentials). Skills are installed into `.agents/skills` (Codex) and
`.claude/skills` (Claude Code) so each project carries its own copy.

**Limits of static checks**: existence/parseability of config files and skill
file completeness do not prove the client trusted the project, loaded the skills,
connected the MCP server, or can call tools. Client authorization and tool
availability are verified separately in Phase 06; static checks report
`trust` as an explicit unverified item.

## doctor reporting split

`nvim-forge doctor` reports these sections separately:
1. `native_tools` (`nvim`, `lx`, conditional `git`)
2. `optional_tools` (`stylua`, `selene`, `lua-language-server`, `emmylua_ls`)
3. `nvim_mcp` (`available`, `version`, `compatible`, `skills_subcommand`,
   discovered skill entries)
4. `project` (`client_configs` for Claude Code/Codex, `skills` completeness for
   `.agents/skills` and `.claude/skills`, and the trust caveat)

Plain native diagnostics succeed without nvim-mcp (warning only). Default
`new`/`init` will precheck nvim-mcp in Phase 03 and support explicit `--no-mcp`.
