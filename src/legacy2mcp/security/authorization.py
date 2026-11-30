"""
Per-adapter tool authorization (issue #17).

An adapter's `authorization` block holds glob patterns over its tool names,
written without the `<adapter_id>_` prefix (`select_*`, not
`orders_select_*`). They are applied to the tools `discover_tools()`
returned, so they can only narrow that set: `allow_write_operations`, the
operation filters and the DB/REST `write` flags stay the ceiling, and a
pattern like `*` can never bring back a write the adapter dropped.

A tool stays visible only if it matches `allowed_tool_patterns` (when that
is set) and none of `denied_tool_patterns`. Deny wins.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Iterable

from legacy2mcp.config import AdapterAuthorizationConfig


def short_tool_name(adapter_id: str, tool_name: str) -> str:
    """The tool name without its `<adapter_id>_` prefix, the form patterns
    are written against."""
    prefix = f"{adapter_id}_"
    return tool_name[len(prefix):] if tool_name.startswith(prefix) else tool_name


@dataclass(frozen=True)
class ToolPolicy:
    allowed: tuple[str, ...] | None
    denied: tuple[str, ...]

    @classmethod
    def from_config(cls, config: AdapterAuthorizationConfig) -> "ToolPolicy":
        allowed = None if config.allowed_tool_patterns is None else tuple(config.allowed_tool_patterns)
        return cls(allowed=allowed, denied=tuple(config.denied_tool_patterns))

    def permits(self, short_name: str) -> bool:
        if any(fnmatchcase(short_name, pattern) for pattern in self.denied):
            return False
        if self.allowed is None:
            return True
        return any(fnmatchcase(short_name, pattern) for pattern in self.allowed)

    def unmatched_patterns(self, short_names: Iterable[str]) -> list[str]:
        """Patterns that match none of `short_names`: most likely a typo, or
        a tool the write gate already hid."""
        names = list(short_names)
        patterns = [*(self.allowed or ()), *self.denied]
        return [p for p in patterns if not any(fnmatchcase(n, p) for n in names)]
