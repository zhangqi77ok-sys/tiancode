"""Tools layer exports with lazy PEP 562 resolution."""

from importlib import import_module
from typing import Any

_LAZY_EXPORTS = {
    "create_file_tools": ("tiancode.tools.file_ops", "create_file_tools"),
    "create_execution_tools": ("tiancode.tools.execution", "create_execution_tools"),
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
