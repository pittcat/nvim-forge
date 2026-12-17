# Development workflows

Run inside a generated project directory. Forge workflows use an isolated
sandbox (temporary HOME/XDG dirs, RPC socket/pipe, `TMPDIR`, fixed cwd) and
never source user Neovim config; `LUA_PATH`/`LUA_CPATH` load the project's
`.lux` tree (skipping the project's own snapshot). Native equivalents work
without Forge/Python:

```bash
lx sync --lua-version 5.1
nvim --headless -u tests/minimal_init.lua -l scripts/test.lua --suite all
nvim --headless -u tests/minimal_init.lua -l tests/smoke.lua   # tui/agent use -l smoke
nvim -l scripts/dev.lua --headless
nvim --headless -u tests/minimal_init.lua -c "checkhealth <ns>" -c "qa!"
nvim --headless -u NONE -c "helptags doc" -c "qa!"
stylua --check .
selene .
```

Forge workflows:
- `dev [--headless] [--keep-env]`: isolated Neovim (interactive inherited stdio
  or headless ready probe; `--listen` RPC address; keep-env keeps sandbox).
- `test [--suite unit|integration|ui|all] [--json] [--keep-artifacts]`: runs
  `scripts/test.lua`; exit 4 on failure/timeout/empty/missing report, 3 on
  missing environment (e.g. mini.test), 2 usage. Timeout via
  `NVIM_FORGE_TEST_TIMEOUT` (default 300s) kills the process tree.
- `check`: required `nvim`/`lx` (missing -> 3); parses manifests/configs,
  checks Lua syntax in real Neovim, health probe; optional `stylua`/`selene`
  warnings (make CI-required via `NVIM_FORGE_REQUIRE_OPTIONAL=stylua,selene`).
- `fmt [--check]`: StyLua only, project Lua files only; missing -> 3.
- `docs [--check]`: generates/validates `doc/tags` and `:help <ns>.txt`;
  `--check` compares in a temp copy and never writes.
- `build`: local validation/artifacts (full packaging/release in current Forge
  versions; see `references/release.md`).

UI screenshots: committed baselines (e.g. `tests/screenshots/*.txt`) compare
with `ignore_attr=true`; failures/missing baselines are never overwritten.
Update explicitly with `NVIM_FORGE_UPDATE_SCREENSHOTS=1` and review.
