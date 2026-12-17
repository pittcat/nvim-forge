# Build and release preparation

- Local project build: `nvim-forge build --json` validates manifest, lockfile,
  modules, Lua syntax and source Git tag, generates a rockspec via
  `lx generate-rockspec`, builds a deterministic runtime-only source tarball
  and writes `dist/` with an artifact manifest (name, version, sha256, size,
  purpose, publishable). Optional explicit stages: `--sync`, `--tests`,
  `--check`, `--verify-install`; `--force` replaces differing existing
  artifacts. No upload occurs.
- Publish is dry-run by default:
  `nvim-forge publish --dry-run --json` lists version, targets, planned argv
  commands and verified artifacts without external side effects.
  `--execute` without `--confirm` fails with `confirmation_required`;
  `--execute --confirm` preflights and stops with `publish_not_performed` in
  this release (real uploads intentionally disabled, no side effects).
  `--target luarocks` fails for Git-only projects such as `tui`.
- Python distribution: `uv build` produces wheel/sdist containing templates and
  the global `nvim-forge` skill resources; install into a clean temporary
  environment and run `nvim-forge --help/new/skill install` outside this repo.
- Plugin distribution:
  - Git/pack: commit/push plugin; consumers use runtimepath/pack declarations
    documented in the project README, or install a built rockspec.
  - LuaRocks: replace `OWNER` in `lux.toml` `[source]`, commit/tag, run
    `lx generate-rockspec --lua-version 5.1 --version <v>`, verify modules and
    runtime deps, then build/install locally for consumer verification.
  - `tui` (morph.nvim Git dep) is Git-only; rockspec contains a Git dependency
    and cannot be published to luarocks.org. Do not claim LuaRocks support.
- Global skill standalone zip: `nvim-forge skill export --output dist/nvim-forge-skill-<v>.zip --json`
  writes the skill tree + manifest with version/hashes; it can be extracted
  independently and is never auto-installed into projects. Packaged wheel/sdist
  also include the same skill tree under `nvim_forge/skills/nvim-forge`.
- Never upload packages, push, install into user global dirs or register
  accounts without explicit user authorization.
