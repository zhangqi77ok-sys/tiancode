"""Core engine layer exports with lazy PEP 562 resolution to keep CLI/guard cold-starts instant."""

from importlib import import_module
from typing import Any

_LAZY_EXPORTS = {
    "TianCodeEngine": ("tiancode.core.engine", "TianCodeEngine"),
    "InMemorySnapshotStore": ("tiancode.core.history", "InMemorySnapshotStore"),
    "GitSnapshotStore": ("tiancode.core.git_store", "GitSnapshotStore"),
    "compute_text_diff": ("tiancode.core.diff", "compute_text_diff"),
    "TaskPlanner": ("tiancode.core.planner", "TaskPlanner"),
    "SubagentRunner": ("tiancode.core.subagent", "SubagentRunner"),
    "SessionStore": ("tiancode.core.session_store", "SessionStore"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    value = getattr(import_module(mod_name), attr_name)
    globals()[name] = value
    return value
