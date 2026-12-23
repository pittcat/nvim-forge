# Project MCP integration and sandbox debugging

## What `new`/`init` create (when MCP enabled, the default)

- `.mcp.json` (Claude Code project scope):
  `mcpServers.nvim = {type:"stdio", command:"nvim-pilot", args:["--connect","auto"]}`.
- `.codex/config.toml` (Codex project config):
  `[mcp_servers.nvim] command = "nvim-pilot"`, `args = ["--connect", "auto"]`.
- Project skills installed by the real executable into `.agents/skills` and
  `.claude/skills` using `nvim-pilot skills install --dir ...` (all ten upstream
  skills and every referenced resource file, including shared references
  expanded). Both trees are
  verified identical; no `nvim-forge` skill is added to projects.
- Precheck requires compatible `nvim-pilot >= 0.8.0` with `skills` subcommand;
  missing/incompatible fails default generation with guidance to install,
  retry or pass `--no-mcp`. `--no-mcp` keeps entries/rules/native workflow and
  omits MCP configs/skills; later default `init` adds them.
- `init` merges configs preserving other servers/comments, preserves
  third-party skills, refuses same-name different content/unparseable configs
  with conflict list and no writes, and rolls back on failure.

## Native fallback and `--no-mcp`

MCP is optional. A project created with `--no-mcp` (or a client that has not
authorized the project) is complete without MCP: native `scripts/test.lua`,
`nvim-forge test`, `check`, `docs`, `build` and `publish --dry-run` work
independently, and no global skill is required. Missing or failing MCP must not
block diagnosis, testing, building or local release; record MCP verification
as not performed in the report.

## Client trust vs static checks

Distinguish: (1) config files exist/parse, (2) client trusted project and
loaded skills, (3) server connected, (4) MCP tool call succeeds. Forge doctor
and static checks prove only (1); trust/approval and real tool calls must be
verified inside each client. Unauthorized/missing client setup falls back to
native `scripts/test.lua` and headless checks. Current client versions checked
in Phase 06 (Codex CLI 0.177.4, Claude Code 2.1.351) are recorded in
`docs/compatibility/nvim-pilot.md`; static/protocol checks are not claimed as
full client integration.

## Sandbox debugging workflow (validated against nvim-pilot 0.8.0)

Use the project-installed upstream `nvim-plugin-dev` skill (and `nvim-debug`
for read-only working-instance diagnosis, `nvim-performance` for timing); do
not copy their implementations into the project or this skill.

1. **Prepare local plugin dirs, keeping the two mini sources separate.**
   `debug_sandbox` custom `plugin_dirs` expects normal Neovim runtime layout
   (`lua/...`). Lux installs dependencies under `.lux/5.1/.../src/`; copy each
   needed dependency's `src/` bytes into a temporary `<plugin>/lua/` directory
   (for example, `morph.nvim` for `tui`). Pass the project directory itself so
   its `lua/`, `plugin/`, `tests/` and `scripts/` are loaded/available.
   - **Project-locked suite:** copy `.lux/5.1/*-mini-nvim@v0.18.0*/src/` bytes
     into a temporary `lua/` runtime dir. This is the suite that decides this
     project's verification.
   The older upstream `lua/mini/test.lua` from commit
   `40384662369322a4f7dfa9323f91e8b0b17b33f0` is also accepted by nvim-pilot
   0.8.0 for comparison; never relabel a run against that older source as the
   project-locked suite.

2. **Freeze effective inputs.** Build one input set reused verbatim by `plan`
   and `create`: ordered `plugin_dirs`, `mode:"custom"`,
   `plugin_source:"copy"`, `allow_network`, `startup_timeout_ms`, `ttl_ms` and
   any other config. Do not omit `ttl_ms` (or another defaulted field) in
   `plan` and send a different explicit value in `create`. `create` may change
   only `action` and add `confirm_trusted:true` with the exact plan
   `trust_digest`.

3. **Plan**: call `debug_sandbox {action:"plan", mode:"custom",
   plugin_dirs:[...], plugin_source:"copy", allow_network:false,
   startup_timeout_ms:60000, ttl_ms:900000}`. Review `entry`, `risks`,
   `requires_confirmation`, `trust_digest`, `plugin_source`,
   `isolation_not_guaranteed`, `network_allowed`, `plugins`. Ask the user for
   trust confirmation; re-plan if config/plugins/source/network/TTL changes.
   The sandbox process runs with the current user's system permissions (not a
   permission sandbox).

4. **Create**: call `debug_sandbox {action:"create", mode:"custom",
   plugin_dirs:[...], plugin_source:"copy", allow_network:false,
   startup_timeout_ms:60000, ttl_ms:900000, confirm_trusted:true,
   trust_digest:"<exact plan digest>"}`. A `confirmation_required` error
   (including a TTL or input mismatch) means stop and show the new plan/digest;
   never retry blindly and never create with a rejected digest. Save
   `experiment_id`, `pid`, `private_root`, `ttl_ms`, `startup_timeout_ms`,
   `isolation_not_guaranteed` and creation time in a note outside the
   experiment, together with the client session identifier. Bound all calls to
   `experiment_id`; never send sandbox code to a working instance.

5. **Baseline tests and fallback**: `debug_run_tests {experiment_id,
   runner:"mini", scope:"suite", project_dir:"<project>", timeout_ms:120000}`.
   Check `counts {pass,fail,error,skip,total}`, `status`, `complete`, `reason`,
   `incomplete_reasons`, `skips`, `failure_names`, `failures`,
   `report_path`, `exit_code`, `timed_out`, `parsed`, `run_id`, `page`.
   `runner_missing`, `runner_invalid`, empty/incomplete/skipped/timeout are
   never a pass. nvim-pilot 0.8.0 accepts the project-locked v0.18.0 file; if a
   run is rejected as `runner_invalid`, record the exact error and attempted
   file identity/digest. Do not swap in a different `mini.test` source to make
   MCP look green. Fall back to native `scripts/test.lua` and `nvim-forge test`,
   and report the MCP test gap separately: a native pass after `runner_invalid`
   still leaves MCP suite verification unverified. A failing project test must
   remain a failure in both paths. Report key/screen/assert replay results
   separately from suite results.

6. **Replay**: `debug_sandbox {action:"run", experiment_id, steps:[...],
   timeout_ms}`. Steps include `lua` (return value), `keys` (`mode:"input"|
   "normal"|"insert"`), `wait` (`condition`, `timeout_ms`), `assert`
   (`lua` or `query`, `op`, `value`, `message`), `command`, `tests`, `screen*`.
   Use bounded waits; record failed step index, expected vs actual, status.

7. **Fix and re-verify**: after source edits, destroy the old copy and create a
   fresh experiment (copy mode does not see source edits; reload only clears
   modules for live/link edits). Re-plan/confirm if inputs changed, re-run
   tests and assertions with same inputs and expected values.

8. **Cleanup on every exit**: in the same client session call
   `debug_sandbox {action:"destroy", experiment_id}` after success, failure,
   timeout or cancellation. Confirm both `cleanup.process_reaped` and
   `cleanup.directory_removed` are true and `action:"list"` shows no live
   experiment. Report residual PIDs/directories; never claim cleanup without
   those checks.

### Restart or interrupted session

First check the current session and `action:"list"`. An empty list or
`unknown experiment` from `destroy` is not proof the directory is gone: compare
the recorded `experiment_id`, `pid`, `private_root` and timestamps with the
actual private directory and process identity (PID plus command/start time;
never PID or directory name prefix alone). Use the new server's read-only
orphan listing (`action:"list_orphans"`, read-only) and explicit
user-confirmed orphan cleanup bound to the current session/digest. If `list`
is empty or `destroy` returns `unknown experiment`, reconcile the recorded
residue manually: only after manual confirmation remove the exact recorded
residue whose ownership and dead processes you have verified. Never use an old
record to destroy a new session's experiment that reuses the same id/name; if
ownership or liveness is uncertain, leave it and report.

Working-instance read-only diagnostics (only after user authorization): use
`nvim-debug`; first verify target/PID via `debug_get_environment`; do not send
sandbox-only code. If MCP cannot connect, run the native headless flow and
record that MCP verification was not performed.
