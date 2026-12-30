"""`[consistency]` and `[capitalization]` schema for tagsmith's `rules.toml`.

Defines the per-check action vocabulary (`CheckAction`, `ConsistencyCheck`), the immutable
`ConsistencyRules` and `CapitalizationRules` values, and the two section parsers that
`ts_rules.parse_rules` calls with the raw TOML tables. An omitted `[consistency]` table
yields report-only rules so an Entry 1A config never starts mutating tracks unasked; a
present one fills unspecified checks from `configured_consistency_defaults()`. Pure: no
I/O; every invalid value raises `ConfigError`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from ts_errors import ConfigError


class CheckAction(StrEnum):
    """Action a consistency check takes when it finds a problem."""

    FIX = "fix"
    REPORT = "report"
    IGNORE = "ignore"


class ConsistencyCheck(StrEnum):
    """The twelve album consistency checks; each value is its `[consistency]` key."""

    WHITESPACE = "whitespace"
    FEATURING = "featuring"
    ARTIST_ALBUM_ARTIST = "artist_album_artist"
    TRACK_NUMBERS = "track_numbers"
    DISC_NUMBERS = "disc_numbers"
    NUMBERING = "numbering"
    ONE_ALBUM_ONE_VALUE = "one_album_one_value"
    COMPILATION = "compilation"
    SORT_FIELDS = "sort_fields"
    FILENAMES = "filenames"
    TAG_VERSIONS = "tag_versions"
    CAPITALIZATION = "capitalization"


#: Checks that never guess a fix: ambiguous cross-track disagreements are only reported.
REPORT_ONLY_CHECKS: Final[frozenset[ConsistencyCheck]] = frozenset(
    {ConsistencyCheck.NUMBERING, ConsistencyCheck.ONE_ALBUM_ONE_VALUE}
)

#: `[consistency]` key guarding on-disk `.mp3` renames.
RENAME_TRACKS_KEY: Final = "rename_tracks"
#: `[capitalization]` key listing values the capitalization check leaves alone.
EXCEPTIONS_KEY: Final = "exceptions"

#: Checks whose configured default is `report`: judgment calls, or on-disk side effects.
_CONFIGURED_REPORT_CHECKS: Final[frozenset[ConsistencyCheck]] = REPORT_ONLY_CHECKS | {
    ConsistencyCheck.FILENAMES,
    ConsistencyCheck.CAPITALIZATION,
}

#: Defaults for unspecified checks when a `[consistency]` table is present.
_CONFIGURED_DEFAULTS: Final[Mapping[ConsistencyCheck, CheckAction]] = MappingProxyType(
    {
        check: (
            CheckAction.REPORT
            if check in _CONFIGURED_REPORT_CHECKS
            else CheckAction.FIX
        )
        for check in ConsistencyCheck
    }
)


@dataclass(frozen=True)
class ConsistencyRules:
    """Resolved immutable per-check actions plus the `rename_tracks` opt-in."""

    actions: Mapping[ConsistencyCheck, CheckAction]
    rename_tracks: bool = False

    def __post_init__(self) -> None:
        """Validate every check has an action and freeze a copy of the mapping."""
        missing = [c.value for c in ConsistencyCheck if c not in self.actions]
        if missing:
            raise ValueError(f"ConsistencyRules.actions is missing checks: {missing}")
        object.__setattr__(self, "actions", MappingProxyType(dict(self.actions)))


@dataclass(frozen=True)
class CapitalizationRules:
    """Values the capitalization check must leave exactly as written."""

    exceptions: frozenset[str] = frozenset()


def default_consistency_rules() -> ConsistencyRules:
    """Return the rules for an omitted `[consistency]` table: every check reports."""
    return ConsistencyRules(
        actions={check: CheckAction.REPORT for check in ConsistencyCheck}
    )


def configured_consistency_defaults() -> Mapping[ConsistencyCheck, CheckAction]:
    """Return the read-only defaults for checks a present `[consistency]` leaves out."""
    return _CONFIGURED_DEFAULTS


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


def _parse_action(check: ConsistencyCheck, raw: object) -> CheckAction:
    """Validate one `[consistency]` action, refusing `fix` on a report-only check."""
    if not isinstance(raw, str):
        raise ConfigError(f"[consistency].{check.value} must be a string")
    try:
        action = CheckAction(raw)
    except ValueError as err:
        raise ConfigError(
            f"invalid action {raw!r} for [consistency].{check.value}"
        ) from err
    if action is CheckAction.FIX and check in REPORT_ONLY_CHECKS:
        raise ConfigError(
            f"[consistency].{check.value} never guesses fixes: use report or ignore"
        )
    return action


def _parse_rename_tracks(raw: object) -> bool:
    """Validate `[consistency].rename_tracks` as a TOML boolean."""
    if not isinstance(raw, bool):
        raise ConfigError(f"[consistency].{RENAME_TRACKS_KEY} must be true or false")
    return raw


# fuzz-target
def parse_consistency_section(raw: object) -> ConsistencyRules:
    """Validate the raw `[consistency]` table (None when omitted) into rules.

    `rename_tracks = true` promotes `filenames` to `fix` and raises `ConfigError`
    when `filenames` is `ignore`, so downstream code tests only the resolved action.
    """
    if raw is None:
        return default_consistency_rules()
    allowed = frozenset({RENAME_TRACKS_KEY, *ConsistencyCheck})
    table = _require_table(raw, "consistency", allowed)
    actions = dict(_CONFIGURED_DEFAULTS)
    for check in ConsistencyCheck:
        if check.value in table:
            actions[check] = _parse_action(check, table[check.value])
    rename_tracks = _parse_rename_tracks(table.get(RENAME_TRACKS_KEY, False))
    if rename_tracks:
        if actions[ConsistencyCheck.FILENAMES] is CheckAction.IGNORE:
            raise ConfigError(
                f"[consistency].{RENAME_TRACKS_KEY} = true needs filenames other "
                "than ignore"
            )
        actions[ConsistencyCheck.FILENAMES] = CheckAction.FIX
    return ConsistencyRules(actions=actions, rename_tracks=rename_tracks)


# fuzz-target
def parse_capitalization_section(raw: object) -> CapitalizationRules:
    """Validate the raw `[capitalization]` table (None when omitted) into rules.

    `exceptions` must be a list of strings that are not empty or whitespace-only.
    """
    if raw is None:
        return CapitalizationRules()
    table = _require_table(raw, "capitalization", frozenset({EXCEPTIONS_KEY}))
    items = table.get(EXCEPTIONS_KEY, [])
    if not isinstance(items, list) or not all(
        isinstance(item, str) and item.strip() for item in items
    ):
        raise ConfigError(
            f"[capitalization].{EXCEPTIONS_KEY} must be a list of non-empty strings"
        )
    return CapitalizationRules(exceptions=frozenset(items))
