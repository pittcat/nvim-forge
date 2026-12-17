"""Reserved adapter for the nvim-mcp executable.

Phase 02 fills in probing and skills subcommands. Phase 01 only reserves the
boundary so help/version commands never require nvim-mcp or an Agent client.
"""

from __future__ import annotations

import os
import shutil

from nvim_forge.adapters.base import Adapter
from nvim_forge.config import ENV_NVIM_MCP


class NvimMcpAdapter(Adapter):
    name = "nvim-mcp"
    binary_name = "nvim-mcp"

    def __init__(self, executable: str | None = None, env: dict[str, str] | None = None) -> None:
        self._explicit = executable
        self._env = env if env is not None else dict(os.environ)

    def resolved_executable(self) -> str | None:
        if self._explicit:
            return self._explicit
        override = self._env.get(ENV_NVIM_MCP)
        if override:
            return override
        return shutil.which(self.binary_name, path=self._env.get("PATH"))

    def is_available(self) -> bool:
        path = self.resolved_executable()
        return bool(path) and (
            (os.path.isabs(path) and os.path.exists(path)) or bool(shutil.which(path))
        )
