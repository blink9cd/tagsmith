"""The `[art]` table of `rules.toml`: which picture-unchanged fixes run, and the sizes.

The tag half accepts and ignores the table (`ts_rules`), so the two halves read one file
and keep separate digests.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ts_rules
from ts_errors import ConfigError


class FixCategory(StrEnum):
    """The picture-unchanged fixes `apply` may run."""

    STRIP_METADATA = "strip_metadata"
    WRITE_SIDECAR = "write_sidecar"
    REMOVE_EXTRA_IMAGES = "remove_extra_images"


#: The fixes `apply` runs when `[art].fix` is absent.
DEFAULT_FIX: Final = frozenset({FixCategory.STRIP_METADATA, FixCategory.WRITE_SIDECAR})
_KEYS: Final = frozenset(
    {"fix", "min_px", "ask_ratio", "max_px", "max_bytes", "sidecar_name"}
)


@dataclass(frozen=True)
class ArtRules:
    """Validated `[art]` settings, with the spec's defaults."""

    fix: frozenset[FixCategory] = field(default=DEFAULT_FIX)
    min_px: int = 1000
    ask_ratio: float = 0.01
    max_px: int = 3000
    max_bytes: int = 2_000_000
    sidecar_name: str = "folder"

    @property
    def digest(self) -> str:
        """A SHA-256 over the canonical settings, recorded in each art run."""
        canonical = {
            "fix": sorted(self.fix),
            "min_px": self.min_px,
            "ask_ratio": self.ask_ratio,
            "max_px": self.max_px,
            "max_bytes": self.max_bytes,
            "sidecar_name": self.sidecar_name,
        }
        raw = json.dumps(canonical, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def _positive_int(raw: Mapping[str, object], key: str, default: int) -> int:
    """Return `raw[key]` as a positive int, or *default* when absent."""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"[art].{key} must be a positive integer")
    return value


def _ratio(raw: Mapping[str, object]) -> float:
    """Return `[art].ask_ratio`, a number from 0 up to (not including) 1."""
    value = raw.get("ask_ratio", ArtRules.ask_ratio)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError("[art].ask_ratio must be a number")
    if not 0 <= value < 1:
        raise ConfigError("[art].ask_ratio must be at least 0 and below 1")
    return float(value)


def _fix(raw: Mapping[str, object]) -> frozenset[FixCategory]:
    """Return `[art].fix` as categories."""
    value = raw.get("fix", sorted(DEFAULT_FIX))
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError("[art].fix must be a list of strings")
    try:
        return frozenset(FixCategory(item) for item in value)
    except ValueError as err:
        raise ConfigError(f"[art].fix: {err}") from err


_RESERVED_SIDECAR_NAMES: Final[frozenset[str]] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{n}" for n in range(1, 10)),
        *(f"LPT{n}" for n in range(1, 10)),
    }
)
_ILLEGAL_SIDECAR_CHARS: Final = frozenset('/\\.:*?"<>|')


def _sidecar_name(raw: Mapping[str, object]) -> str:
    """Return `[art].sidecar_name`: one path segment with no extension."""
    value = raw.get("sidecar_name", ArtRules.sidecar_name)
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(
            ord(c) < 0x20 or ord(c) == 0x7F or c in _ILLEGAL_SIDECAR_CHARS
            for c in value
        )
        or value.upper() in _RESERVED_SIDECAR_NAMES
    ):
        raise ConfigError("[art].sidecar_name must be a file name with no extension")
    return value


def parse_art_section(raw: object) -> ArtRules:
    """Validate the `[art]` table *raw* (None: absent) into `ArtRules`."""
    if raw is None:
        return ArtRules()
    if not isinstance(raw, dict):
        raise ConfigError("[art] must be a table")
    unknown = set(raw) - _KEYS
    if unknown:
        raise ConfigError(f"unknown keys in [art]: {sorted(unknown)}")
    min_px = _positive_int(raw, "min_px", ArtRules.min_px)
    max_px = _positive_int(raw, "max_px", ArtRules.max_px)
    if max_px < min_px:
        raise ConfigError("[art].max_px must be at least [art].min_px")
    return ArtRules(
        fix=_fix(raw),
        min_px=min_px,
        ask_ratio=_ratio(raw),
        max_px=max_px,
        max_bytes=_positive_int(raw, "max_bytes", ArtRules.max_bytes),
        sidecar_name=_sidecar_name(raw),
    )


def load_art_rules(path: Path | None, environ: Mapping[str, str]) -> ArtRules:
    """Load `[art]` from the rules file `ts_rules.read_rules_text` finds."""
    text = ts_rules.read_rules_text(path, environ)
    if text is None:
        return ArtRules()
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as err:
        raise ConfigError(f"invalid rules TOML: {err}") from err
    return parse_art_section(doc.get("art"))
