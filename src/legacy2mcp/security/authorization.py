"""
Per-adapter tool authorization (issue #17).

An adapter's `authorization` block holds glob patterns over its tool names,
written without the `<adapter_id>_` prefix (`select_*`, not
`orders_select_*`). They are applied to the tools `discover_tools()`
returned, so they can only narrow that set: `allow_write_operations`, the
operation filters and the DB/REST `write` flags stay the ceiling, and a
pattern like `*` can never bring back a write the adapter dropped.

A tool stays visible only if it matches `allowed_tool_patterns` (when that
is set) and none of `denied_tool_patterns`. Deny wins. Those two lists are
the same for every caller and are applied once, at startup.

`roles` narrows further, per caller: once an adapter has a `roles` map, a
caller sees only the tools that match one of its role's patterns. A role
the map doesn't list, and a caller with no role, get none of the adapter's
tools. This check runs on every request, with the role of the caller
behind that request.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Iterable, Mapping

from legacy2mcp.config import AdapterAuthorizationConfig


def short_tool_name(adapter_id: str, tool_name: str) -> str:
    """The tool name without its `<adapter_id>_` prefix, the form patterns
    are written against."""
    prefix = f"{adapter_id}_"
    return tool_name[len(prefix):] if tool_name.startswith(prefix) else tool_name


def _matches_any(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


@dataclass(frozen=True)
class ToolPolicy:
    allowed: tuple[str, ...] | None
    denied: tuple[str, ...]
    # None = no per-role rule; otherwise role -> the patterns that role may use.
    roles: Mapping[str, tuple[str, ...]] | None = None

    @classmethod
    def from_config(cls, config: AdapterAuthorizationConfig) -> "ToolPolicy":
        allowed = None if config.allowed_tool_patterns is None else tuple(config.allowed_tool_patterns)
        roles = (
            None
            if config.roles is None
            else {name: tuple(patterns) for name, patterns in config.roles.items()}
        )
        return cls(allowed=allowed, denied=tuple(config.denied_tool_patterns), roles=roles)

    def permits(self, short_name: str) -> bool:
        """The static allow/deny patterns, the same for every caller."""
        if _matches_any(short_name, self.denied):
            return False
        if self.allowed is None:
            return True
        return _matches_any(short_name, self.allowed)

    def permits_role(self, short_name: str, role: str | None) -> bool:
        """The per-role patterns: True when there is no `roles` map, else only
        when `role` is listed and one of its patterns matches. A caller with
        no role (None) is never listed."""
        if self.roles is None:
            return True
        patterns = self.roles.get(role) if role is not None else None
        return patterns is not None and _matches_any(short_name, patterns)

    def unmatched_patterns(self, short_names: Iterable[str]) -> list[str]:
        """Allow/deny patterns that match none of `short_names`: most likely a
        typo, or a tool the write gate already hid."""
        names = list(short_names)
        patterns = [*(self.allowed or ()), *self.denied]
        return [p for p in patterns if not any(fnmatchcase(n, p) for n in names)]

    def unmatched_role_patterns(self, short_names: Iterable[str]) -> list[tuple[str, str]]:
        """(role, pattern) pairs whose pattern matches none of `short_names`."""
        names = list(short_names)
        return [
            (role, pattern)
            for role, patterns in (self.roles or {}).items()
            for pattern in patterns
            if not any(fnmatchcase(n, pattern) for n in names)
        ]
