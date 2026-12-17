# nvim-forge CLI reference

```text
nvim-forge new NAME [--template basic|library|tui|agent|rpc] [--path DIR] [--no-mcp] [--dry-run] [--json]
nvim-forge init [--path DIR] [--template basic|library|tui|agent|rpc] [--no-mcp] [--dry-run] [--json]
nvim-forge templates [--json]
nvim-forge doctor [--json]
nvim-forge bootstrap [--dry-run] [--execute --tool lx --target-dir DIR] [--json]
nvim-forge dev [--headless] [--keep-env]
nvim-forge test [--suite unit|integration|ui|all] [--json] [--keep-artifacts]
nvim-forge check [--json]
nvim-forge fmt [--check]
nvim-forge docs [--check]
nvim-forge build [--version V] [--lua-version 5.1] [--sync] [--tests] [--check] [--verify-install] [--force] [--json]
nvim-forge publish [--dry-run] [--execute --confirm] [--target git|luarocks|all] [--version V] [--json]
nvim-forge skill list|show NAME|install --target-dir DIR [--dry-run]|uninstall --target-dir DIR|export --output FILE [--force]
```

Global flags: `--version`, `--verbose` (tracebacks for unexpected errors).

## Output and exit codes

- `--json` writes `schema_version: "nvim-forge/v1"` envelope to stdout:
  `command`, `status`, `data`, `diagnostics`, `error`, `message`. Diagnostics
  and human error summaries go to stderr.
- Exit codes: `0` success; `1` general failure (not implemented, conflict,
  check/fmt/docs failure); `2` usage/safety error; `3` environment/tool error or
  missing required tool; `4` generated project test failure/timeout;
  `5` build/publish failure.

## Path and name rules

- `new --path DIR` is the parent directory (target `DIR/NAME`); `init --path
  DIR` is the existing project directory. Generated projects store their
  template and names in `.nvim-forge.json`; `init` reuses that metadata,
  detects older templates safely, or accepts an explicit `--template`.
- Names are one safe path component; traversal, separators, Windows reserved
  names, trailing dot/space, control chars and non-ASCII names (for generated
  Lua identifiers) are rejected. `new` refuses existing targets; `--dry-run`
  writes nothing.
- Environment overrides (never PATH mutation): `NVIM_FORGE_NVIM`,
  `NVIM_FORGE_LX`, `NVIM_FORGE_GIT`, `NVIM_FORGE_NVIM_MCP`, optional
  `NVIM_FORGE_STYLUA`/`SELENE`/`LUALS`/`EMMYLUA`,
  `NVIM_FORGE_REQUIRE_OPTIONAL`, `NVIM_FORGE_TEST_TIMEOUT`,
  `NVIM_FORGE_UPDATE_SCREENSHOTS=1`.

## Skill management

`nvim-forge skill ...` manages only the optional global `nvim-forge` skill into
an explicit `--target-dir`. It is distinct from `nvim-mcp skills ...` (upstream
project skills). `new`/`init` never install the global Forge skill.
`skill export --output FILE` writes a standalone deterministic zip (fixed
timestamps, `nvim-forge/` tree plus `.nvim-forge-manifest.json` with version,
file hashes); it refuses to overwrite unless `--force`.
