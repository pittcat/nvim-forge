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
- Omitting `NAME` installs every file bundled with the installed nvim-mcp
  version: the 9 skills' `SKILL.md` files plus their referenced
  `references/*.md`, `templates/*.lua`, and helper files. The exact file count
  is owned by nvim-mcp and is not pinned by Forge (the 0.7.2 binary emits a
  larger shared-reference expansion than the earlier 0.6.x layout).
- Shared references are expanded into each skill (e.g. `connection-safety.md`
  under `nvim-mcp`, `nvim-debug`, `nvim-plugin-dev` has identical content).
  The binary's expanded output differs from the sibling repository's
  `skills/shared` layout, so Forge must install via the binary, never by copying
  sibling files.
- Re-running install on an untouched directory is idempotent: exit 0 and
  `result: 0 created, 0 replaced, <installed-file-count> skipped`.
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


## Phase 06 verification (2026-12-17)

### MCP stdio protocol (real binary 0.7.2)
- stdio transport is newline-delimited JSON-RPC 2.0 (not Content-Length).
- Verified `initialize` (`protocolVersion: "2024-11-05"`, `clientInfo`),
  `notifications/initialized`, `tools/list` (13 tools including
  `debug_sandbox`, `debug_run_tests`, `debug_reproduce_issue`,
  `debug_get_environment`) using a local test driver. No model/API key used.

### Sandbox debugging loop (real binary 0.7.2 + real tui project)
- Project scoped config `.mcp.json` command `nvim-mcp --connect auto` launched
  the server in tests; no global Forge skill installed.
- `debug_sandbox` `action:"plan"`, `mode:"custom"`, `plugin_source:"copy"`,
  `allow_network:false` returns `entry`, `risks`, `requires_confirmation`,
  `trust_digest`, `plugin_source`, `isolation_not_guaranteed`, `network_allowed`,
  `plugins`. `create` without `confirm_trusted` or with a wrong digest returns
  JSON-RPC error `data.error_type = "confirmation_required"` and creates
  nothing. `create` with the exact digest returns `experiment_id`, `pid`,
  `private_root`, `ttl_ms`, `status:"ready"`, `network_allowed:false`,
  `isolation_not_guaranteed:false`.
- `plugin_dirs` must use normal Neovim runtime layout (`lua/...`). Lux
  installs dependencies under `.lux/5.1/.../src`; tests/guidance prepare local
  dependency dirs with `lua/` (morph.nvim from the installed tree, plus a
  pinned upstream mini.test for the `mini` runner). Passing the project dir
  and morph shim allows the tui panel to open in the sandbox.
- `debug_run_tests` `runner:"mini"`, `scope:"suite"`, `project_dir:<project>`,
  `timeout_ms:120000`:
  - nvim-mcp 0.7.2 verifies `lua/mini/test.lua` against pinned upstream commit
    `40384662369322a4f7dfa9323f91e8b0b17b33f0` (blake3
    `dd27ee6e7c5e375cb1d2133ab6c9c1d9fe139fbf167281941f80a1ebc19b4dd8`).
    Template-pinned mini.nvim v0.18.0 `test.lua` is rejected as
    `runner_invalid` with the expected-pinned-hash diagnostic; supplying a
    plugin_dir with the pinned upstream file yields `runner:"mini"` and full
    results. Without any mini plugin dir the call fails with
    `runner_missing`.
  - Broken key handler (`-` incrementing instead of decrementing) baseline:
    `complete:true`, `status:"failed"`, `counts:{pass:6, fail:1, total:7}`,
    `failure_names` populated, `exit_code != 0`, `timed_out:false`. Fixed
    source in a fresh experiment: `status:"passed"`, `complete:true`,
    `counts:{pass:7, fail:0, skip:0}`, `exit_code:0`, `parsed:true`.
- `debug_sandbox` `action:"run"` with steps:
  - broken keys `+` then `-` with assertion `count == 0` fails at
    failed step (`actual:2`, `expected:0`), `verdict:"fail"`/not pass.
  - wait step `condition:"false"`, `timeout_ms:150` yields step
    `status:"timeout"`, `verdict:"invalid"`, not a pass.
  - fixed source: `+` -> count 1, `-` -> count 0, `q` closes panel;
    wait/assert verify `is_open()==false`, windows restored, global keymaps
    unchanged, panel buffer removed; all steps ok, `verdict:"pass"`.
    Note: morph.nvim lazily keeps one module-level hidden textlock probe
    scratch buffer after first key dispatch (upstream behavior); tests assert
    plugin-owned windows/buffers/keymaps/extmarks rather than total buffers.
- `destroy` returns `cleanup.process_reaped:true`,
  `cleanup.directory_removed:true`; `action:"list"` then returns
  `experiments:[]`. A separate working Neovim instance (isolated HOME/socket,
  marker + buffer lines + command existence + PID) was unchanged throughout.
- Sandbox runs with current user permissions; network disabled default is
  best-effort offline, not a security boundary (confirmed in plan risks).

### Client discovery (versions checked; no tool calls claimed)
- **Claude Code 2.1.351**: `claude mcp list` with isolated HOME/cwd inside a
  default-generated basic project discovered `.mcp.json` and reported:
  `nvim: nvim-mcp --connect auto - ⏸ Pending approval (run claude to approve)`.
  This confirms project config discovery and an explicit pending trust
  prompt; approval, skill loading and tool invocation were not performed in a
  client session.
- **Codex CLI 0.177.4**: `codex mcp list` with isolated CODEX_HOME/cwd
  reported `No MCP servers configured yet` because the project was untrusted;
  official config reference states Codex loads project-scoped
  `.codex/config.toml` only when the project is trusted. Trust prompt, skill
  loading and tool invocation were not driven non-interactively.
- Both clients remain **client-unverified for actual MCP tool calls**; the
  server/protocol and sandbox tools were verified with the local MCP driver.
  User global configs were not modified (isolated HOME/CODEX_HOME/temp dirs).

## Agent E2E findings and Forge limits (2026-12-17)

The black-box E2E run (`reports/AGENT_E2E_REPORT.md`) exercised nvim-mcp 0.7.2
with a project locked to `mini.nvim v0.18.0` and recorded these limits; they
are documented in the Forge skill and generated project debugging rules:

- **Two mini sources (KTD1).** The project-locked `.lux/5.1/*-mini-nvim@v0.18.0*/src/`
  files are the suite that counts. nvim-mcp 0.7.2 only trusts the control
  upstream `lua/mini/test.lua` from commit
  `40384662369322a4f7dfa9323f91e8b0b17b33f0` and rejects the pinned project file
  as `runner_invalid`. Keep the control file as a separate comparison; never
  relabel its run as the project-locked suite. On rejection, record the error
  and fall back to native `scripts/test.lua` / `nvim-forge test`; native pass
  still leaves MCP suite verification unverified and real test failures remain
  failures.
- **TTL/input consistency.** Use one frozen input set (ordered `plugin_dirs`,
  `plugin_source:"copy"`, `allow_network`, `startup_timeout_ms`, `ttl_ms`) for
  both `plan` and `create`; a `confirmation_required` response requires showing
  the new plan/digest to the user and re-confirming, never a blind retry.
- **Restart residue.** After MCP server restart/interruption, old 0.7.2
  `destroy` can return `unknown experiment` and `list` can be empty while
  `private_root` remains. Save session/experiment/PID/private path/time outside
  the sandbox, destroy in the same session on every exit, verify
  `cleanup.process_reaped`, `cleanup.directory_removed` and `list`, and after a
  restart reconcile recorded process identity (PID plus command/start time)
  and directory ownership before user-confirmed manual cleanup; never delete by
  prefix or PID alone or reuse an old record for a new session. Newer recovery
  actions (`list_orphans`/`cleanup_orphan`) are not verified here and must be
  tested before claiming support.
- **Unchanged verified behavior.** Real 0.7.2 plan/create trust digest,
  `confirmation_required` with no created experiment, key/screen replay,
  `runner_missing` without a mini plugin dir, and destroy cleanup fields were
  verified earlier on this page. These claims remain scoped to the tested
  binary `54b3df0fa360e2136af2084729ce6b6ede120f66` and client discovery does
  not prove client tool calls.
