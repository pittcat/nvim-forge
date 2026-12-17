# Project MCP integration and sandbox debugging

## What `new`/`init` create (when MCP enabled, the default)

- `.mcp.json` (Claude Code project scope):
  `mcpServers.nvim = {type:"stdio", command:"nvim-mcp", args:["--connect","auto"]}`.
- `.codex/config.toml` (Codex project config):
  `[mcp_servers.nvim] command = "nvim-mcp"`, `args = ["--connect", "auto"]`.
- Project skills installed by the real executable into `.agents/skills` and
  `.claude/skills` using `nvim-mcp skills install --dir ...` (all nine upstream
  skills, 33 files each, including shared references expanded). Both trees are
  verified identical; no `nvim-forge` skill is added to projects.
- Precheck requires compatible `nvim-mcp >= 0.7.2` with `skills` subcommand;
  missing/incompatible fails default generation with guidance to install,
  retry or pass `--no-mcp`. `--no-mcp` keeps entries/rules/native workflow and
  omits MCP configs/skills; later default `init` adds them.
- `init` merges configs preserving other servers/comments, preserves
  third-party skills, refuses same-name different content/unparseable configs
  with conflict list and no writes, and rolls back on failure.

## Client trust vs static checks

Distinguish: (1) config files exist/parse, (2) client trusted project and
loaded skills, (3) server connected, (4) MCP tool call succeeds. Forge doctor
and static checks prove only (1); trust/approval and real tool calls must be
verified inside each client. Unauthorized/missing client setup falls back to
native `scripts/test.lua` and headless checks. Current client versions checked
in Phase 06 (Codex CLI 0.177.4, Claude Code 2.1.351) are recorded in
`docs/compatibility/nvim-mcp.md`; static/protocol checks are not claimed as
full client integration.

## Sandbox debugging workflow (validated against nvim-mcp 0.7.2)

Use the project-installed upstream `nvim-plugin-dev` skill (and `nvim-debug`
for read-only working-instance diagnosis, `nvim-performance` for timing); do
not copy their implementations into the project or this skill.

1. **Prepare local plugin dirs.** `debug_sandbox` custom `plugin_dirs` expects
   normal Neovim runtime layout (`lua/...`). Lux installs dependencies under
   `.lux/5.1/.../src/`; expose needed runtime/test deps as local dependency
   directories with `lua/` (e.g. morph.nvim for `tui`, pinned upstream
   mini.test for the `mini` runner). The project directory itself is passed so
   its `lua/`, `plugin/`, `tests/` are loaded/available.
2. **Plan**: call `debug_sandbox {action:"plan", mode:"custom",
   plugin_dirs:[...], plugin_source:"copy", allow_network:false}`. Review
   `entry`, `risks`, `requires_confirmation`, `trust_digest`, `plugin_source`,
   `isolation_not_guaranteed`, `network_allowed`, `plugins`. Ask the user for
   trust confirmation; re-plan if config/plugins/source/network changes. The
   sandbox process runs with the current user's system permissions (not a
   permission sandbox).
3. **Create**: call `debug_sandbox {action:"create", mode:"custom",
   plugin_dirs:[...], plugin_source:"copy", allow_network:false,
   confirm_trusted:true, trust_digest:"<exact plan digest>"}`
   (`startup_timeout_ms` default 60000, `ttl_ms` default 900000). Save
   `experiment_id`, `pid`, `private_root`, `ttl_ms`,
   `isolation_not_guaranteed`. A `confirmation_required` error means stop and
   show the new plan/digest. Bound all calls to `experiment_id`; never send
   sandbox code to a working instance.
4. **Baseline tests**: `debug_run_tests {experiment_id, runner:"mini",
   scope:"suite", project_dir:"<project>", timeout_ms:120000}`. Check
   `counts {pass,fail,error,skip,total}`, `status`, `complete`, `reason`,
   `incomplete_reasons`, `skips`, `failure_names`, `failures`,
   `report_path`, `exit_code`, `timed_out`, `parsed`, `run_id`, `page`.
   `runner_missing`, `runner_invalid`, empty/incomplete/skipped/timeout are
   never a pass. nvim-mcp 0.7.2 verifies the pinned upstream mini.test file
   (commit 4038466...); if project-pinned mini.nvim v0.18.0 is rejected as
   `runner_invalid`, supply a plugin_dir with the pinned upstream file or use
   native `scripts/test.lua` (and record the coverage gap).
5. **Replay**: `debug_sandbox {action:"run", experiment_id, steps:[...],
   timeout_ms}`. Steps include `lua` (return value), `keys` (`mode:"input"|
   "normal"|"insert"`), `wait` (`condition`, `timeout_ms`), `assert`
   (`lua` or `query`, `op`, `value`, `message`), `command`, `tests`, `screen*`.
   Use bounded waits; record failed step index, expected vs actual, status.
6. **Fix and re-verify**: after source edits, destroy the old copy and create a
   fresh experiment (copy mode does not see source edits; reload only clears
   modules for live/link edits). Re-plan/confirm if needed, re-run tests and
   assertions; compare before/after with same inputs and expected values.
7. **Cleanup**: `debug_sandbox {action:"destroy", experiment_id}`; confirm
   `cleanup.process_reaped` and `cleanup.directory_removed`, and `action:"list"`
   shows no live experiment. Report residual PIDs/directories.

Working-instance read-only diagnostics (only after user authorization): use
`nvim-debug`; first verify target/PID via `debug_get_environment`; do not send
sandbox-only code. If MCP cannot connect, run the native headless flow and
record that MCP verification was not performed.
