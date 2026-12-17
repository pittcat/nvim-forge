# Tool compatibility matrix

Verified locally on 2026-12-17 (Linux x86_64). macOS and Windows branches exist
in code but are **not locally verified**; Phase 07 CI covers them.

| Tool | Role | Requirement | Verified version | Resolution | Missing behavior |
|---|---|---|---|---|---|
| `nvim` | Plugin runtime, tests, headless probes | `>= 0.10.0`, LuaJIT | 0.13.0-dev-ac8459a (LuaJIT 2.1.1774896198, API level 14) | `NVIM_FORGE_NVIM` or `PATH` | `doctor` exit 3; templates unusable |
| `lx` | Lua dependency manager | `>= 0.55.10` | lux-cli 0.55.10 | `NVIM_FORGE_LX` or `PATH` | `doctor` exit 3 |
| `git` | Repository init / optional fetch | any recent | git 2.43.0 | `NVIM_FORGE_GIT` or `PATH` | conditional: warning in `doctor`, needed for fetching |
| `nvim-mcp` | Project MCP config + Skills install + debug tools | `>= 0.7.2`, `skills` subcommand | 0.7.2 (`sha:54b3df0f...`) | `NVIM_FORGE_NVIM_MCP` or `PATH` | `doctor` warning only; default `new`/`init` precheck fails unless `--no-mcp` |
| `stylua` | Lua formatter (`fmt`, `check`) | optional (CI-required when configured) | 2.7.0 verified locally (release zip sha256 `0614b17b21f02f8ac6f39723c5a2f1920c3421ecefa4e5a79e0e7a871d821849`, dedicated tools dir) | `NVIM_FORGE_STYLUA` or `PATH` | `check`: warning; `fmt`: exit 3 |
| `selene` | Lua linter | optional | missing locally | `NVIM_FORGE_SELENE` or `PATH` | `check` warning; optional |
| `lua-language-server` | LuaLS | optional | missing locally | `NVIM_FORGE_LUALS` or `PATH` | optional diagnostic only |
| `emmylua_ls` | EmmyLua LSP | optional | missing locally | `NVIM_FORGE_EMMYLUA` or `PATH` | optional diagnostic only |

Neovim probe details:
- Lua implementation is detected from `jit.version`; native C modules must be
  compiled for the Lua 5.1 ABI used by LuaJIT.
- `NeovimAdapter.probe_native_module()` loads a module with
  `package.loadlib` inside headless Neovim and classifies failures as
  `ok`, `missing_file`, `abi_mismatch`, or `other` (e.g. undefined symbol,
  wrong ELF class, Win32 bad image).
- Minimum supported Neovim is declared as 0.10.0 (0.12.0 for `tui`); local
  tests ran on 0.13.0-dev. Phase 07 adds CI jobs pinned to Neovim 0.10.4,
  0.12.7 and 0.13.0, but the GitHub Actions matrix has not been executed
  locally yet — see [platforms.md](platforms.md) for verified/unverified
  status.

## Command runner guarantees

- `CommandRunner` always uses argv lists, never `shell=True`.
- Explicit `cwd`, explicit environment (minimal allowlist: PATH/HOME/XDG/TMP/
  locale/proxy variables; tokens and unrelated variables are dropped), explicit
  timeout, captured or streamed output.
- POSIX: child runs in a new session; timeouts kill the whole process group.
  Windows: `CREATE_NEW_PROCESS_GROUP` + `taskkill /F /T` (code branch unverified
  locally).
- Shell metacharacters, spaces and non-ASCII arguments pass literally.

## bootstrap policy

- Default (`nvim-forge bootstrap`, `--dry-run`): prints missing tools, sources,
  pinned URLs/checksums and actions; writes nothing.
- `--execute --tool lx --target-dir DIR`: only Linux x86_64 with pinned SHA-256
  is implemented; downloads to a temp dir, verifies checksum, extracts only the
  `lx` member, refuses overwrite, never changes PATH.
- Other tools/platforms: manual instructions only; no shell pipes, no sudo, no
  automatic network installs.
- Known local provisioning used for development: Lux 0.55.10 release tarball
  verified against SHA-256 `676fb1ea3f7cc533b8e56d69038d8e041125f07e16dffcd48b4e4a641cfbba8c`
  and extracted under `~/.local/share/nvim-forge-tools/lux-0.55.10/`.
