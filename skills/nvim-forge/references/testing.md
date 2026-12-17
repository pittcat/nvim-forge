# Testing rules and reports

- Framework: `mini.test` from pinned `mini-nvim` v0.18.0 (Lux test dependency).
- Layers: `tests/unit/test_*.lua` (pure logic), `tests/integration/test_*.lua`
  (child Neovim commands/state/health/transports), `tests/ui/test_*.lua`
  (child screen + keys + reference screenshot). `library` also has standalone
  `tests/pure_lua_spec.lua` (Lua 5.1 + LuaJIT via `nvim -l`).
- Native entry `scripts/test.lua`:
  `nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite unit|integration|ui|all [--report PATH]`.
  Exit codes: `0` pass, `1` failure/empty cases, `2` invalid args, `3` missing
  mini.test. It resolves project root from its own path (works from any cwd).
- Forge `test` parses the `nvim-forge.test/v1` report; reports case counts only
  when a valid report exists (`fine_grained_cases`), never invents counts for
  missing/invalid reports; empty cases/missing report/timeout/failure -> exit 4.
  Skipped cases are tracked via wrapped `MiniTest.skip`.
- Failure gates: injected failing case, skipped case, timeout killing process
  tree and cleaning sandbox, missing test dependency -> environment error,
  missing required tools in `check`, missing optional tools warnings, UI baseline
  mismatch/no overwrite.
- `--keep-artifacts` preserves `runner-report.json` and `test.log` in the
  sandbox; otherwise sandbox is cleaned and failure details appear in
  diagnostics/JSON.
