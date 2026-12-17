# Template selection

Run `nvim-forge templates --json` for the live manifest (features,
requirements, capabilities, generated files).

| ID | Use when | Native tests | Runtime deps / distribution |
|---|---|---|---|
| `basic` | Standard Neovim plugin: `setup`, one command, status, checkhealth | unit/integration/ui mini.test + smoke | none; Git/pack, rockspec |
| `library` | Pure Lua deterministic library, usable outside Neovim without `vim` | mini.test unit + standalone Lua 5.1/LuaJIT spec + smoke | none; copy `lua/`, rockspec |
| `tui` | Interactive floating panel with keys/screen tests | unit/integration/ui + smoke | pinned Git `morph-nvim` v0.2.4; **Git-only**, not LuaRocks publishable |
| `agent` | Streaming agent session, replaceable transport, local fixture/mock CLI, streaming UI | unit/integration + smoke | none; Git/pack, rockspec |
| `rpc` | Local JSON-RPC 2.0 over stdio with strict framing/timeout/cancel/shutdown | unit/integration + smoke | none; Git/pack, rockspec |

All templates share `AGENTS.md`/`CLAUDE.md`, `.agents/rules/`, native
`lux.toml`/`lux.lock`, `tests/minimal_init.lua`, `scripts/test.lua`,
`scripts/dev.lua`, docs and default MCP configs/project skills (unless
`--no-mcp`). Features such as `plugin_entry`, `pure_lua`, `tui`, `streaming`,
`jsonrpc`, `runtime_dependencies`, `consumer_install` and
`luarocks_publishable` are queryable in JSON.

Native (Rust/C) templates are not part of this MVP.
