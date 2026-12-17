# Build and release preparation

- Local project build: `nvim-forge build --json` validates manifest, lockfile,
  Lua syntax and prepares artifacts in the project's `dist/` with an artifact
  manifest (name, version, sha256, purpose). Published by the Forge CLI; no
  network or publishing occurs.
- Publish is dry-run by default:
  `nvim-forge publish --dry-run --json` lists version, targets, planned
  commands and artifacts without external side effects. Real publishing
  requires explicit `--execute` plus user confirmation and is never performed
  by this skill automatically.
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
- Global skill standalone zip: `nvim-forge build`/release artifacts include the
  skill tree + manifest with version/hashes; consumers install it separately
  into a user-level skills dir (never auto-installed into projects).
- Never upload packages, push, install into user global dirs or register
  accounts without explicit user authorization.
