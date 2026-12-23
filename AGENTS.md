# AGENTS.md — nvim-forge repository

## Scope

This repository develops the `nvim-forge` Python CLI (Python 3.12+, uv) that
scaffolds Neovim plugin projects whose Lua dependencies are managed by Lux
(`lx`). Do not introduce `mise` or `nvelope`.

## Layout

- `src/nvim_forge/cli.py` — Typer CLI parsing, rendering and exit codes only.
- `src/nvim_forge/workflows/` — orchestration; returns `Result`, never prints/exits.
- `src/nvim_forge/adapters/` — external process adapters (Neovim, Lux, Git, nvim-pilot).
- `src/nvim_forge/scaffolding/` — template manifests and generators.
- `src/nvim_forge/templates/` — packaged template resources (importlib.resources).
- `tests/` — unit, integration, e2e and template tests.
- `docs/plans/` — phase development plans (read-only source of truth).
- `docs/adr/`, `docs/compatibility/`, `docs/development/` — decisions and matrices.
- `reports/` — per-phase reports and `STATUS.md`.

## Rules

- Business layers never print, call `sys.exit`, or depend on Typer directly.
- Never invoke external commands with `shell=True`; pass explicit argv, cwd, env, timeout.
- Never modify user global configuration, PATH, or install tools silently.
- Never overwrite existing files/projects; reject path traversal and symlink escapes.
- Every test result reported must come from a real command execution.
- Reports are written in Chinese; source, CLI commands and commit messages in English.
- Never create, switch, merge, rebase, or delete Git branches (or perform similar
  branch operations) without explicit permission from the user; ask first and
  otherwise work on the current branch.
- Run quality gates before each commit:
  `uv run ruff check . && uv run ruff format --check . && uv run ty check src tests && uv run pytest`.
