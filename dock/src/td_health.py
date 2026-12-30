"""Health-check Dock dispatch argv builders for ``td_dispatch``.

Maps the eight ``tagsmith health`` Dock actions — five album-scoped under **More** and
**Undo** (``health-scan-album``, ``health-gain-album``, ``health-undo-gain-album``,
``health-genres-album``, ``health-undo-genres-album``) and three library-scoped under
**Library** (``health-scan-library``, ``health-gain-library``, ``health-genres-library``)
— to their ``tagsmith.py health`` argv and whether post-write ``tag_refresh`` applies.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Final

#: Album-scoped health modes mapped to ``(extra_args, supports_refresh)``.
_HEALTH_ITEM_SPECS: Final[Mapping[str, tuple[tuple[str, ...], bool]]] = {
    "health-scan-album": (("--mode", "scan", "--progress-lines"), False),
    "health-gain-album": (
        ("--mode", "apply", "--check", "gain", "--progress-lines"),
        True,
    ),
    "health-undo-gain-album": (
        ("--mode", "undo", "--check", "gain", "--progress-lines"),
        True,
    ),
    "health-genres-album": (
        ("--mode", "apply", "--check", "genres", "--progress-lines"),
        True,
    ),
    "health-undo-genres-album": (
        ("--mode", "undo", "--check", "genres", "--progress-lines"),
        True,
    ),
}

#: Library-scoped health modes mapped to ``(extra_args, supports_refresh)``.
_HEALTH_GLOBAL_SPECS: Final[Mapping[str, tuple[tuple[str, ...], bool]]] = {
    "health-scan-library": (("--mode", "scan"), False),
    "health-gain-library": (("--mode", "apply", "--check", "gain"), True),
    "health-genres-library": (("--mode", "apply", "--check", "genres"), True),
}

#: Album-scoped health dispatch mode names.
HEALTH_ITEM_MODES: Final[tuple[str, ...]] = tuple(_HEALTH_ITEM_SPECS)
#: Library-scoped health dispatch mode names.
HEALTH_GLOBAL_MODES: Final[tuple[str, ...]] = tuple(_HEALTH_GLOBAL_SPECS)


def health_item_argv(
    mode: str,
    item: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> tuple[list[str], bool]:
    """Build ``tagsmith.py health --album`` argv and return ``(argv, supports_refresh)``."""
    spec = _HEALTH_ITEM_SPECS.get(mode)
    if spec is None:
        raise ValueError(f"unsupported album health dispatch mode: {mode}")
    extra, supports_refresh = spec
    return (
        [python, str(script), "health", "--album", str(item), *extra],
        supports_refresh,
    )


def health_global_argv(
    mode: str,
    library: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> tuple[list[str], bool]:
    """Build ``tagsmith.py health --library`` argv and return ``(argv, supports_refresh)``."""
    spec = _HEALTH_GLOBAL_SPECS.get(mode)
    if spec is None:
        raise ValueError(f"unsupported library health dispatch mode: {mode}")
    extra, supports_refresh = spec
    return (
        [python, str(script), "health", "--library", str(library), *extra],
        supports_refresh,
    )
