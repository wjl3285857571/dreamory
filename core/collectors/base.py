"""Reserved ``collect`` extension interface (Protocol & schema only; no implementation in v0.4.0).

See ``docs/COLLECTOR_API.md`` for design rationale and future implementation rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class NormalizedTurn:
    """Normalized natural-language turn produced by a future collector."""

    agent_id: str
    session_id: str
    ts: str
    user: str
    assistant: str
    path: str = ""


@runtime_checkable
class SessionCollector(Protocol):
    """Reserved read-only session collector contract (unimplemented in v0.4.0)."""

    agent_id: str

    def detect(self) -> bool:
        """Return True when the target agent's local session store exists."""
        ...

    def collect_since(self, since_ts: Optional[str] = None) -> list[NormalizedTurn]:
        """Read-only incremental collection of natural-language turns since ``since_ts``."""
        ...
