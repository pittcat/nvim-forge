# nvim-forge

Scaffolding and workflow CLI for maintainable Neovim plugins. Python + uv build
the forge; [Lux](https://lux.lumen-labs.org/) (`lx`) manages Lua dependencies in
generated plugin projects. `mise` and `nvelope` are explicitly not used.

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- For project generation and workflows: Neovim, Lux (`lx`), Git
- Optional: `nvim-mcp` (installed project skills and Agent client configuration)

Generated plugin users do **not** need Python, uv or nvim-forge to run a
published plugin.

## Quickstart (development)

```bash
uv sync --locked
uv run nvim-forge --help
uv run nvim-forge --version
```

Run the quality gates:

```bash
uv lock --check
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run ty check src tests
uv run pytest
```

## Generate a plugin project

```bash
# Default: validates with real Neovim, writes files in a staging directory,
# installs nvim-mcp client configs + project skills, then lands atomically.
uv run nvim-forge new awesome.nvim
uv run nvim-forge new awesome.nvim --template basic --path ./projects

# Skip MCP configs/skills (they can be added later with default init):
uv run nvim-forge new awesome.nvim --no-mcp

# Add missing engineering files to an existing plugin (never overwrites):
uv run nvim-forge init
uv run nvim-forge init --path ./existing.nvim --dry-run

# List templates and capability requirements:
uv run nvim-forge templates --json
```

`new --path DIR` places the project in `DIR/NAME`; `init --path DIR` targets the
existing project directory itself. Name normalization previews the mapping:
`awesome.nvim` -> namespace `awesome`, command `:AwesomeStatus`, rock package
`awesome`, plugin file `plugin/awesome.lua`.

Generated projects contain `AGENTS.md` + `CLAUDE.md` pointing to the same
`.agents/rules/`, local nvim-mcp skills in `.agents/skills/` and
`.claude/skills/`, `.mcp.json` + `.codex/config.toml` (when MCP is enabled),
native tests (`tests/smoke.lua`), `scripts/dev.lua`, `doc/`, `lux.toml` and
rules — no Python/uv/Forge runtime requirement for plugin consumers.

## CLI contract

```text
nvim-forge new NAME [--template basic] [--path DIR] [--no-mcp] [--dry-run] [--json]
nvim-forge init [--path DIR] [--no-mcp] [--dry-run] [--json]
nvim-forge templates [--json]
nvim-forge doctor [--json]
nvim-forge bootstrap [--dry-run] [--json]
nvim-forge dev [--headless] [--keep-env]
nvim-forge test [--suite unit|integration|ui|all] [--json] [--keep-artifacts]
nvim-forge check [--json]
nvim-forge fmt [--check]
nvim-forge docs [--check]
nvim-forge build [--json]
nvim-forge publish [--dry-run] [--json]
nvim-forge skill list|show|install|uninstall ...
```

Global flags: `--verbose` shows tracebacks for unexpected errors.

`--json` writes a versioned envelope (`schema_version: "nvim-forge/v1"`) to
stdout: `command`, `status`, `data`, `diagnostics`, `error`, `message`.
Diagnostics and human error summaries always go to stderr.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | General failure (including not-implemented commands) |
| 2 | Usage or invalid input (including unsafe paths) |
| 3 | Environment/tool problem (missing or incompatible required tool) |
| 4 | Generated project test failure |
| 5 | Build or publish failure |

## Development docs

- [ADR-001: Python/uv + Lux toolchain](docs/adr/ADR-001-toolchain-uv-lux.md)
- [ADR-002: CLI stack and dependency policy](docs/adr/ADR-002-cli-stack.md)
- Phase reports: `reports/NN-REPORT.md`, status summary: `reports/STATUS.md`

## License

MIT
