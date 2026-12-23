# Generated project layout

```text
project/
  AGENTS.md, CLAUDE.md        # same generated content; read before editing
  .agents/rules/*.md           # shared rules (architecture, lua-style, neovim-api, dependencies, testing, debugging, interactive-testing)
  .agents/skills/<name>/       # upstream nvim-pilot skills (when MCP enabled)
  .claude/skills/<name>/       # same upstream skills for Claude Code (when MCP enabled)
  .mcp.json                    # Claude Code project stdio config (nvim-pilot --connect auto)
  .codex/config.toml           # Codex project stdio config ([mcp_servers.nvim])
  lua/<namespace>/...          # plugin/library implementation
  plugin/<namespace>.lua       # lightweight entry (not for library)
  tests/unit|integration|ui/   # mini.test suites; tests/smoke.lua; tests/minimal_init.lua
  tests/scenarios/*.md         # tui: panel.md; agent: stream.md (repeatable terminal scenarios)
  scripts/test.lua             # native mini.test runner + JSON report
  scripts/dev.lua              # isolated dev launcher
  doc/<namespace>.txt          # Neovim help
  README.md                    # usage, native commands, dependencies, consumer install
  lux.toml, lux.lock           # Lux manifest/lockfile (commit lux.lock; .lux/ ignored)
```

- Rules are repository files referenced by relative paths from both
  `AGENTS.md` and `CLAUDE.md`; clients are not assumed to auto-discover rules.
- Every template's `.agents/rules/interactive-testing.md` explains when to use
  native mini.test, trusted MCP checks or optional real-terminal (`agent-tty`)
  verification, and links tui/agent scenarios when they exist. `agent-tty` and
  MCP are optional; neither belongs in `lux.toml` or plugin runtime code.
- Generated scenario files are Markdown for humans/agents, not native test
  discovery targets; `scripts/test.lua` only collects `test_*.lua` suites.
- `new`/`init` never include the global `nvim-forge` skill in a project.
- Project skills come from the installed `nvim-pilot` binary at generation/init
  time (never copied from a source checkout); re-running default `init`
  verifies/repairs completeness.
- After entering the project, prefer its `AGENTS.md`/`CLAUDE.md`, rules,
  README and native commands over this global skill. `nvim-forge` is a one-time
  generator/workflow shortcut; `nvim-forge init --dry-run` previews safe updates.
  Older projects with differing entries or rules report conflicts; preview,
  compare with a temporary new project and merge manually instead of expecting
  an automatic upgrade.
