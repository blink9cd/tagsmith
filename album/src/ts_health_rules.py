"""`[health]` and `[genres]` schema for tagsmith's `rules.toml`.

Defines the immutable `HealthRules` and `GenreRules` values and the two section parsers
that `ts_rules.parse_rules` calls with the raw TOML tables. Omitting either section yields
backward-compatible defaults. Pure: no I/O; every invalid value raises `ConfigError`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from ts_errors import ConfigError

#: Default MP3Gain album target in dB.
DEFAULT_GAIN_TARGET_DB: Final = 99.0
#: Minimum allowed `[health].gain_target_db` value.
MIN_GAIN_TARGET_DB: Final = 75.0
#: Maximum allowed `[health].gain_target_db` value.
MAX_GAIN_TARGET_DB: Final = 105.0

#: Default minimum bitrate (kbps) considered for fake-320 detection.
DEFAULT_FAKE_320_MIN_KBPS: Final = 256
#: Minimum allowed `[health].fake_320_min_kbps` value.
MIN_FAKE_320_MIN_KBPS: Final = 192
#: Maximum allowed `[health].fake_320_min_kbps` value.
MAX_FAKE_320_MIN_KBPS: Final = 320

#: Default spectral cutoff frequency (Hz) for fake-320 detection.
DEFAULT_FAKE_320_CUTOFF_HZ: Final = 16500
#: Minimum allowed `[health].fake_320_cutoff_hz` value.
MIN_FAKE_320_CUTOFF_HZ: Final = 12000
#: Maximum allowed `[health].fake_320_cutoff_hz` value.
MAX_FAKE_320_CUTOFF_HZ: Final = 20000

#: Allowed keys inside `[health]`.
_HEALTH_KEYS: Final[frozenset[str]] = frozenset(
    {"gain_target_db", "fake_320_min_kbps", "fake_320_cutoff_hz"}
)
#: Allowed keys inside `[genres]`.
_GENRES_KEYS: Final[frozenset[str]] = frozenset({"canonical", "map"})
#: Shared empty read-only mapping used as the default for `GenreRules.mapping`.
_EMPTY_MAP: Final[Mapping[str, str]] = MappingProxyType({})


@dataclass(frozen=True)
class HealthRules:
    """Resolved immutable settings from `[health]`."""

    gain_target_db: float = DEFAULT_GAIN_TARGET_DB
    fake_320_min_kbps: int = DEFAULT_FAKE_320_MIN_KBPS
    fake_320_cutoff_hz: int = DEFAULT_FAKE_320_CUTOFF_HZ


@dataclass(frozen=True)
class GenreRules:
    """Resolved immutable vocabulary and rewrite map from `[genres]`."""

    canonical: tuple[str, ...] = ()
    mapping: Mapping[str, str] = _EMPTY_MAP

    def __post_init__(self) -> None:
        """Freeze a defensive copy of `mapping` so callers cannot mutate it."""
        object.__setattr__(self, "mapping", MappingProxyType(dict(self.mapping)))


def _require_table(
    raw: object, name: str, allowed: frozenset[str]
) -> dict[str, object]:
    """Return *raw* as a table, rejecting a non-table or any key outside *allowed*."""
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] must be a table")
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"unknown keys in [{name}]: {sorted(unknown)}")
    return raw


def _parse_bounded_float(
    table: Mapping[str, object],
    key: str,
    default: float,
    low: float,
    high: float,
) -> float:
    """Validate an optional finite numeric option within `[low, high]`."""
    if key not in table:
        return default
    val = table[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ConfigError(f"[health].{key} must be a number")
    result = float(val)
    if not math.isfinite(result) or not (low <= result <= high):
        raise ConfigError(f"[health].{key} must be between {low} and {high}")
    return result


def _parse_bounded_int(
    table: Mapping[str, object],
    key: str,
    default: int,
    low: int,
    high: int,
) -> int:
    """Validate an optional integer option within `[low, high]`."""
    if key not in table:
        return default
    val = table[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ConfigError(f"[health].{key} must be an integer")
    if not (low <= val <= high):
        raise ConfigError(f"[health].{key} must be between {low} and {high}")
    return val


def _parse_canonical(raw: object) -> tuple[str, ...]:
    """Validate `[genres].canonical` as a list of unique, non-empty stripped strings."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError("[genres].canonical must be a list of strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError("[genres].canonical items must be non-empty strings")
        cleaned = item.strip()
        if cleaned in seen:
            raise ConfigError(f"duplicate entry in [genres].canonical: {cleaned!r}")
        seen.add(cleaned)
        result.append(cleaned)
    return tuple(result)


def _reject_map_cycles(mapping: Mapping[str, str]) -> None:
    """Raise `ConfigError` when `[genres.map]` contains a self-mapping or any cycle."""
    for src, dst in mapping.items():
        if src == dst:
            raise ConfigError(f"[genres.map] self-mapping is not allowed: {src!r}")
    for start in mapping:
        seen: set[str] = {start}
        curr = mapping[start]
        while curr in mapping:
            if curr in seen:
                raise ConfigError(f"[genres.map] contains a cycle involving {curr!r}")
            seen.add(curr)
            curr = mapping[curr]


def _parse_genre_map(raw: object) -> Mapping[str, str]:
    """Validate `[genres.map]` as an acyclic table of non-empty stripped string pairs."""
    if raw is None:
        return _EMPTY_MAP
    if not isinstance(raw, dict):
        raise ConfigError("[genres].map must be a table")
    parsed: dict[str, str] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ConfigError("[genres.map] keys must be non-empty strings")
        if not isinstance(val, str) or not val.strip():
            raise ConfigError(
                f"[genres.map] value for {key!r} must be a non-empty string"
            )
        clean_key = key.strip()
        clean_val = val.strip()
        if clean_key in parsed:
            raise ConfigError(f"duplicate key in [genres.map]: {clean_key!r}")
        parsed[clean_key] = clean_val
    _reject_map_cycles(parsed)
    return MappingProxyType(parsed)


# fuzz-target
def parse_health_rules(raw: object) -> HealthRules:
    """Validate the raw `[health]` table (None when omitted) into `HealthRules`."""
    if raw is None:
        return HealthRules()
    table = _require_table(raw, "health", _HEALTH_KEYS)
    return HealthRules(
        gain_target_db=_parse_bounded_float(
            table,
            "gain_target_db",
            DEFAULT_GAIN_TARGET_DB,
            MIN_GAIN_TARGET_DB,
            MAX_GAIN_TARGET_DB,
        ),
        fake_320_min_kbps=_parse_bounded_int(
            table,
            "fake_320_min_kbps",
            DEFAULT_FAKE_320_MIN_KBPS,
            MIN_FAKE_320_MIN_KBPS,
            MAX_FAKE_320_MIN_KBPS,
        ),
        fake_320_cutoff_hz=_parse_bounded_int(
            table,
            "fake_320_cutoff_hz",
            DEFAULT_FAKE_320_CUTOFF_HZ,
            MIN_FAKE_320_CUTOFF_HZ,
            MAX_FAKE_320_CUTOFF_HZ,
        ),
    )


# fuzz-target
def parse_genre_rules(raw: object) -> GenreRules:
    """Validate the raw `[genres]` table (None when omitted) into `GenreRules`."""
    if raw is None:
        return GenreRules()
    table = _require_table(raw, "genres", _GENRES_KEYS)
    return GenreRules(
        canonical=_parse_canonical(table.get("canonical")),
        mapping=_parse_genre_map(table.get("map")),
    )
