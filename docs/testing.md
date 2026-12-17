# Testing and project workflows

This document describes the Forge workflows (`dev`, `test`, `check`, `fmt`,
`docs`, `build`) and the equivalent native commands inside generated projects.
Forge CLI is a convenience layer; every workflow has a native entry that works
without Python, uv or nvim-forge.

## Isolated runtime environments

`workflows/isolated_env.py` creates a fresh sandbox for every workflow:

- Dedicated `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`,
  `XDG_CACHE_HOME`, `XDG_RUNTIME_DIR`, `TMPDIR`/`TEMP`/`TMP`; Windows also gets
  `USERPROFILE`, `LOCALAPPDATA`, `APPDATA` pointing into the sandbox.
- RPC address: a temporary Unix socket under the sandbox `run/` directory, or
  a unique `\\.\pipe\nvim-forge-<uuid>` pipe on Windows.
- Environment allowlist: `PATH`, locale/terminal basics, proxy variables, and
  sandbox overrides. Secrets (tokens/keys), `LUA_INIT`, `VIMINIT` and user
  config are not inherited. `NVIM_FORGE_UPDATE_SCREENSHOTS` is the only
  test-specific passthrough.
- `LUA_PATH`/`LUA_CPATH` are built from the project's `.lux/` tree (runtime
  and test dependencies, skipping the `.lux` snapshot of the project itself).
- Neovim runs with `-u tests/minimal_init.lua -i NONE`, fixed cwd = project
  root, and no user `init.lua`; no global LuaRocks or user installs are used.
- Sandboxes are removed after the command unless `--keep-env` / `--keep-artifacts`
  explicitly keeps them. Results report the kept path when applicable.

`tests/minimal_init.lua` repeats the Lux path discovery natively (needed for
native commands) and explicitly sources `plugin/*.lua` so tests also work
under mini.test child processes started with `--clean` (`--noplugin`).

## Test stack (ADR-003)

- Framework: `mini.test` from `mini.nvim` v0.18.0 pinned as a Lux Git test
  dependency (`[test_dependencies]`), installed into the project tree by
  `lx sync --lua-version 5.1`. Nothing is installed globally.
- Test layers:
  - `tests/unit/test_*.lua`: pure Lua logic in the isolated host (no child).
  - `tests/integration/test_*.lua`: command registration/lazy require, setup
    validation/idempotency, real `:checkhealth` buffer assertions in a child
    Neovim.
  - `tests/ui/test_*.lua`: real child Neovim 80x24 screen, key input
    (`G`, `<CR>`), cursor/state assertions, structured screen text checks and a
    reference screenshot comparison (`ignore_attr = true`).
- UI baseline: `tests/screenshots/status_ui.txt` is committed. Normal runs
  fail on mismatch or missing baseline and never overwrite it. Explicit update:
  ```bash
  NVIM_FORGE_UPDATE_SCREENSHOTS=1 nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite ui
  ```
  Forge `test` also honors `NVIM_FORGE_UPDATE_SCREENSHOTS=1` in its isolated
  environment.
- `tests/smoke.lua` remains a dependency-free quick smoke check.

## Native commands (generated project root)

```bash
lx sync --lua-version 5.1
nvim --headless -u tests/minimal_init.lua -c "luafile tests/smoke.lua" -c "qa!"
nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite unit
nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite integration
nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite ui
nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite all --report /tmp/report.json
nvim -l scripts/dev.lua [--headless] [--keep-env] [-- <nvim args>...]
nvim --headless -u tests/minimal_init.lua -c "checkhealth <namespace>" -c "qa!"
nvim --headless -u NONE -c "helptags doc" -c "qa!"
stylua --check .
selene .
```

Native `scripts/test.lua` exit codes: `0` pass, `1` test failure/empty cases,
`2` invalid arguments, `3` missing `mini.test` (run `lx sync`). It resolves the
project root from its own path, so it works from any cwd.

## Forge workflows

### `nvim-forge dev [--headless] [--keep-env]`
- Interactive (default): spawns Neovim with inherited stdio (terminal input
  works), isolated env, project minimal init and `--listen <rpc_address>`.
- `--headless`: runs a startup probe (`dev: ready`) and exits.
- `--keep-env`: keeps the sandbox and prints `dev environment kept: <path>`.

### `nvim-forge test [--suite unit|integration|ui|all] [--json] [--keep-artifacts]`
- Unsupported suite → usage error (exit 2).
- Runs `scripts/test.lua` via Neovim in an isolated sandbox; machine-readable
  report is written inside the sandbox artifacts directory.
- Exit codes: `0` pass (non-empty cases, no failures), `4` test failure /
  timeout / empty or missing report (never counted as pass), `3` environment
  error (e.g. missing `mini.test`/nvim), `2` usage error.
- Timeout: default 300s, override with `NVIM_FORGE_TEST_TIMEOUT` seconds (or
  workflow argument in tests). On timeout, `CommandRunner` kills the whole
  process group/tree on POSIX/Windows.
- `--json` data: `schema: nvim-forge.test/v1`, `runner: "mini.test"`, `suite`,
  `state` (`passed|failed|timeout|environment_error|usage_error`),
  `fine_grained_cases`, `counts` (`passed/failed/skipped/total`),
  `cases` (`name/file/suite/state/fails/notes`), `suites`, `duration_ms`,
  `exit_code`, `artifacts`.
- Case-level counts are reported only when the runner's JSON report was
  actually produced and parsed (`fine_grained_cases: true`); otherwise counts
  are `null` and the suite is reported as failed. Skipped cases are marked by
  wrapping `MiniTest.skip` during execution.
- `--keep-artifacts` keeps the sandbox and reports artifact paths for
  `runner-report.json` and `test.log`; without it the sandbox is removed and
  failure details are included in diagnostics/JSON.

### `nvim-forge check [--json]`
- Required tools: `nvim` (probe compatibility) and `lx`; missing/incompatible
  → exit 3.
- Checks: `lux.toml`/`lux.lock` parse, project config JSON/TOML parse, entry
  module/plugin/tests/scripts presence, real Neovim LuaJIT syntax parsing of
  all project Lua files, and a real health-module probe in an isolated env.
- Optional tools `stylua` and `selene`: reported as `missing` with warnings;
  when present, `stylua --check` and `selene` are executed and failures make
  `check` exit 1. `NVIM_FORGE_REQUIRE_OPTIONAL=stylua,selene` makes missing
  listed tools CI-required (exit 3).
- Exit codes: `0` ok (optional warnings allowed), `1` check failure, `3`
  required tool issue.

### `nvim-forge fmt [--check]`
- Uses StyLua only (no duplicate formatter); resolves `NVIM_FORGE_STYLUA` or
  `stylua` on PATH; missing → exit 3 with hint.
- Passes only project Lua files under `lua/`, `plugin/`, `tests/`, `scripts/`
  (relative paths, fixed cwd = project root). `--check` passes `--check` and
  never writes. Failure → exit 1 with tool output diagnostics.

### `nvim-forge docs [--check]`
- Non-check: runs real `helptags doc`, writes `doc/tags`, then verifies
  `:help <namespace>.txt` resolves via runtimepath.
- `--check`: requires `doc/tags`, regenerates tags in a temporary copy and
  compares content; verifies `:help` resolution; writes nothing. Missing tags
  report `helptags_missing`; stale content reports `helptags_outdated`.
- When help changes: run `nvim-forge docs`, review and commit `doc/tags`
  together with the help change, then run `nvim-forge docs --check`.
- Failures → exit 1 with explicit diagnostic (missing docs, helptags error,
  outdated tags, help lookup failure).

### `nvim-forge build [--version V] [--lua-version 5.1] [--sync] [--tests] [--check] [--verify-install] [--force] [--json]`
- Always: validates `lux.toml`/`lux.lock`/modules/Lua syntax and release Git
  tag; generates a normalized rockspec with `lx generate-rockspec`; validates
  package/version/source tag/modules/dependencies; writes deterministic runtime
  `dist/<pkg>-<v>.tar.gz`, `dist/<pkg>-<v>-1.rockspec` and
  `dist/manifest.json` (`name`, `version`, `sha256`, `size`, `purpose`, etc.).
- Explicit optional stages: `--sync` (`lx sync` in isolated sandbox),
  `--tests` (full test suite), `--check` (static checks), `--verify-install`
  (local `lx install-rockspec` into temp tree + independent Neovim require).
- Refuses differing existing artifacts without `--force`; preserves a
  user-edited root rockspec. The validation step writes
  `<package>-<version>-1.rockspec` in the project root (absent → appears on
  success; custom bytes preserved with `existing_rockspec_preserved`; failure
  restores prior state with no new residue; symlinks refused). Delivery builds
  use an isolated copy, record pre-build state and collect artifacts only from
  `dist/`; do not commit root generated files by default or batch-delete/ignore
  all `*.rockspec`.
- Git-only runtime deps mark `publishable: false` and skip `--verify-install`
  (`verify_install_skipped`); a skipped install check is not a passed one.
  `publish --dry-run` reports `luarocks` `blocked` for such projects, while
  `source_owner_placeholder` is a separate warning that replacing `OWNER` does
  not lift.

## Safe headless validation checks

Ad-hoc headless checks should use the `wrapper.lua` entry documented in
`skills/nvim-forge/references/testing.md`: protect `loadfile` and execution
with `pcall`, write errors to stderr and exit with `cquit 1`, and exit `qa!` on
success. Launch with explicit argv/cwd/env in its own process group and a
timeout; on timeout terminate the group, bounded force-kill and reap, then
remove only this run's temporary directory. Real-subprocess coverage lives in
`tests/integration/test_headless_validation.py`.

### `nvim-forge publish [--dry-run] [--execute --confirm] [--target git|luarocks|all] [--version V] [--json]`
- Default dry-run reports version, targets, planned argv commands and verified
  artifacts; no network/file/command side effects.
- `--execute` without `--confirm` → exit 2 `confirmation_required`;
  `--execute --confirm` → exit 5 `publish_not_performed` (real uploads
  intentionally disabled; no side effects).
- Git-only projects block the LuaRocks target; explicit `--target luarocks`
  fails `publish_restricted` (exit 5).

## Environment variables

| Variable | Purpose |
|---|---|
| `NVIM_FORGE_NVIM/LX/GIT/NVIM_MCP` | Explicit executable overrides (no PATH mutation) |
| `NVIM_FORGE_STYLUA/SELENE/EMMYLUA/LUALS` | Optional tool overrides |
| `NVIM_FORGE_REQUIRE_OPTIONAL` | Comma-separated optional tools treated as CI-required by `check` |
| `NVIM_FORGE_TEST_TIMEOUT` | Seconds before the test workflow kills the run |
| `NVIM_FORGE_UPDATE_SCREENSHOTS=1` | Explicitly regenerate UI reference screenshots |

## Failure gates verified

- Deliberate failing mini.test case → native exit 1 / Forge exit 4 with case
  diagnostics; removed test restores pass.
- Deliberate skip → reported separately as `skipped`.
- Timeout injection → process tree killed, exit 4, state `timeout`, sandbox
  cleaned.
- Missing `mini.test` (no `lx sync`) → exit 3 with `lx sync` hint.
- Missing required `nvim`/`lx` in `check` → exit 3.
- Missing optional `stylua`/`selene` → warning only; present-but-failing tool
  → exit 1 or 3 as documented.
- UI baseline mismatch/absence → UI suite fails without rewriting baseline;
  explicit update regenerates it.


## Global Forge skill and MCP integration tests

- Global skill installer: `nvim-forge skill list|show|install --target-dir DIR
  [--dry-run]|uninstall --target-dir DIR` (see `skills/nvim-forge/` and
  `docs/compatibility/nvim-mcp.md`). Installer is transactional, refuses to
  overwrite user-modified/untracked files and symlinks, writes a manifest with
  version + sha256 hashes, and removes only unmodified owned files on
  uninstall. `new`/`init` never install it into projects or user globals.
- Real MCP end-to-end test (`tests/e2e/test_tui_mcp_debug.py`) spawns the
  project-configured `nvim-mcp --connect auto`, plans/creates copy sandboxes
  with trust digest confirmation, verifies `confirmation_required`,
  `runner_missing` and timeout branches, reproduces a tui key regression,
  fixes it in a fresh experiment, verifies cleanup and that a separate working
  Neovim instance is unchanged.
- Generated project debugging rules document the validated nvim-mcp 0.7.2
  sandbox args, plugin_dirs layout for Lux dependencies, pinned mini.test
  runner requirement, and client trust distinction.
- Tests use local smart-HTTP full-history git mirrors of the pinned upstream
  tags (populated via git CLI and served on 127.0.0.1) through a pytest
  fixture so real `lx sync` is fast and deterministic without flaky libgit2
  network behavior; real GitHub direct sync is also verified in earlier phases.


## Phase 07 build and release tests

- `tests/unit/test_publish_workflow.py`: publish dry-run plan, confirmation
  refusal, disabled real upload (`publish_not_performed`), Git-only LuaRocks
  restriction, artifact hash/version/manifest validation and no-side-effect
  snapshots; rockspec module ordering normalization.
- `tests/unit/test_skill_installer.py`: standalone deterministic skill zip
  export (9 files + manifest, overwrite refusal, extraction).
- `tests/integration/test_build_release_real.py` (real tools): full build with
  `--sync --tests --check --verify-install`; artifact manifest hashes/purposes;
  runtime-only source archive; deterministic rebuild; `--force` conflict
  handling; root rockspec preservation; independent LuaRocks-style consumer
  install/rollback; native Git pack clone consumption/rollback; real LuaRocks
  pure-Lua dependency (`inspect 3.1.3`) consumer and pack dependency limitation;
  `tui` Git-only build/publish restriction.
- `tests/integration/test_release_packaging.py`: `uv build` wheel/sdist,
  `uv tool install` clean wheel install outside the repository, all five
  templates generated from the installed wheel, Git track/clone hidden-file
  completeness, dev/test/build/skill install/export from the wheel, sdist wheel
  rebuild and resource-set equality, home-path/credential checks.
- `tests/integration/test_offline_workflows.py`: pre-synced `.lux` offline
  tests/dev/check/build with dead proxies; local smart-HTTP fixture mirror sync
  with no external network; unreachable-remote limitation.
- CI YAML: `.github/workflows/ci.yml`, `.github/workflows/release.yml`; tool
  installer scripts `.github/scripts/install-tools.{sh,ps1}` and composite
  action `.github/actions/setup-tools/action.yml`.


## Phase 08 acceptance and defect regression

- `tests/integration/test_scaffold_basic.py::test_new_permission_denied_parent_reports_clean_error`
  covers D-01: `new` into an unwritable parent fails with structured
  `target_not_writable` (exit 2) and writes nothing.
- `tests/unit/test_template_catalog.py::test_readmes_document_native_release_steps_without_forge`
  covers D-02/D-03: every template README documents native release steps
  (`git tag`, `lx generate-rockspec`, local consumer verification or Git-only
  limitation) with no `lsx` typo.
- Full acceptance evidence (13 scenarios, commands, checks, JUnit/log outputs)
  is under `reports/acceptance/`; summary in `reports/08-REPORT.md` and
  `reports/FINAL_REPORT.md`.
