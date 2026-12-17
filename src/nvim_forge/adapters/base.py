"""Adapter boundary: external programs are invoked here, not in business logic."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CommandResult:
    """Structured outcome of an external command invocation."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration_seconds: float = 0.0
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class Adapter(ABC):
    """Base class for tool adapters."""

    name: str

    @abstractmethod
    def is_available(self) -> bool:
        """Return whether the backing executable is resolvable."""
