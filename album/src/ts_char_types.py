"""Character-normalization policy types shared across tagsmith's core modules.

Defines the enum vocabulary (`CharPreset`, `CharAction`, `CharKind`) and the immutable
`CharRules` configuration value consumed by character normalization and CLI/config
parsing. Pure: no I/O, no external dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class CharPreset(StrEnum):
    """Named character-policy presets governing non-ASCII and typographic normalization."""

    KEYS_ONLY = "keys-only"
    KEYS_AND_ACCENTS = "keys-and-accents"
    MAC_KEYBOARD = "mac-keyboard"


class CharAction(StrEnum):
    """Action taken when a character class is encountered in a tag value."""

    FIX = "fix"
    REPORT = "report"
    IGNORE = "ignore"


class CharKind(StrEnum):
    """Distinct classes of characters governed by a `CharRules` policy."""

    COMPATIBILITY = "compatibility"
    CURLY_QUOTES = "curly-quotes"
    DASHES_ELLIPSIS = "dashes-ellipsis"
    INVISIBLE = "invisible"
    ACCENTS = "accents"


@dataclass(frozen=True)
class CharRules:
    """Resolved immutable character-handling policy for a tagsmith run."""

    preset: CharPreset
    actions: Mapping[CharKind, CharAction]
    keep_values: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """Validate every `CharKind` has an action and freeze the actions mapping."""
        missing = [kind.value for kind in CharKind if kind not in self.actions]
        if missing:
            raise ValueError(f"CharRules.actions is missing character kinds: {missing}")
        object.__setattr__(self, "actions", MappingProxyType(dict(self.actions)))
