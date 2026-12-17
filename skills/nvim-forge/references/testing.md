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

## Safe headless validation checks

Ad-hoc headless checks must end explicitly on both success and failure. Use a
wrapper that protects loading and execution, writes errors to stderr and exits
with `cquit 1`; on success it runs `qa!`:

```lua
local script = _G.arg and _G.arg[1]
local ok, err = pcall(function()
  assert(script, "missing script path argument")
  local chunk, load_err = loadfile(script)
  if not chunk then error(load_err, 0) end
  return chunk()
end)
if ok then
  vim.cmd("qa!")
else
  io.stderr:write("headless validation failed: " .. tostring(err) .. "\n")
  io.stderr:flush()
  vim.cmd("cquit 1")
end
```

Run `nvim --headless -u tests/minimal_init.lua -l wrapper.lua <script.lua>`
from an outer process with explicit argv, cwd, minimal env, its own process
group and a timeout. A normal script returns 0; load errors and assertion
errors exit non-zero promptly while keeping the `file:line` location in stderr.
On timeout terminate the process group first, then bounded force-kill and wait
for reaping, and finally remove only this run's temporary directory. Check
that no wrapper, child Neovim or temp directory from the run remains; an
unrelated working Neovim instance must stay alive. The acceptance plan's
isolated consumer stage repeats these checks around the client Bash timeout
(P2-4).
