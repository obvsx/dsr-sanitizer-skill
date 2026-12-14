"""Optional add-ons, detected once and used automatically when importable.

This is the only module that imports third-party code, and only on request.
`DSR_NO_ADDONS=1` makes every add-on unavailable (tests, light edition checks).
"""

from __future__ import annotations

import importlib
import importlib.util
import os

NAMES = ("pymorphy3", "natasha", "defusedxml", "mcp")

# What `get(name)` imports for each add-on.
_MODULES = {
    "pymorphy3": "pymorphy3",
    "natasha": "natasha",
    "defusedxml": "defusedxml.ElementTree",
    "mcp": "mcp",
}

_cache: dict[str, object] = {}
_errors: dict[str, str] = {}  # why an installed add-on failed to import (e.g. numpy missing)
_reset_hooks: list = []


def disabled() -> bool:
    return os.environ.get("DSR_NO_ADDONS", "").strip().lower() in ("1", "true", "yes")


def get(name: str):
    """The add-on's module, or None when it is missing or add-ons are off."""
    if disabled():
        return None
    if name not in _cache:
        try:
            _cache[name] = importlib.import_module(_MODULES[name])
        except Exception as exc:  # missing, or broken install: fall back to the stdlib path
            _cache[name] = None
            _errors[name] = f"{type(exc).__name__}: {exc}"
    return _cache[name]


def error(name: str) -> str | None:
    """Why `get(name)` returned None after an import attempt, if it failed with an error."""
    return _errors.get(name)


def installed(name: str) -> bool:
    """Cheap check (no import) used for the backends line."""
    if disabled():
        return False
    if name in _cache:
        return _cache[name] is not None
    try:
        return importlib.util.find_spec(_MODULES[name].split(".")[0]) is not None
    except (ImportError, ValueError):
        return False


def available() -> dict[str, bool]:
    return {name: get(name) is not None for name in NAMES}


def on_reset(hook) -> None:
    """Register a callback run by `reset()` (backends drop their caches)."""
    _reset_hooks.append(hook)


def reset() -> None:
    """Forget detection results, e.g. after DSR_NO_ADDONS changed (tests)."""
    _cache.clear()
    _errors.clear()
    for hook in _reset_hooks:
        hook()


def backends_line() -> str:
    """Human line listing the active backends, shown by --version and reports."""
    parts = []
    if installed("pymorphy3"):
        parts.append("case forms: pymorphy3")
    elif disabled():
        parts.append("case forms: built-in rules (add-ons off)")
    else:
        parts.append("case forms: built-in rules (pymorphy3 not installed)")
    if installed("natasha"):
        from .find import detect  # a real load: an installed natasha may still lack numpy
        parts.append("name detection: natasha" if detect.available()
                     else f"name detection: off (natasha failed to load: {detect.load_error()})")
    else:
        parts.append("name detection: off (natasha not installed)" if not disabled()
                     else "name detection: off")
    parts.append("XML: defusedxml" if installed("defusedxml") else "XML: stdlib")
    parts.append("MCP: available" if installed("mcp") else "MCP: not available")
    return " · ".join(parts)
