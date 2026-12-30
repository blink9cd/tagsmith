"""TOML rules engine for tagsmith (`rules.toml` parsing, validation, and digest).

Loads and validates `rules.toml` (schema 1) into an immutable `Rules` object with a
deterministic SHA-256 `digest`. Re-exports `CharPreset`, `CharAction`, `CharKind`, and
`CharRules` from `ts_char_types`, `CheckAction`, `ConsistencyCheck`,
`ConsistencyRules`, and `CapitalizationRules` from `ts_consistency_rules`, and
`HealthRules` and `GenreRules` from `ts_health_rules`, without duplicating definitions.
Rejects any hard-protected frame named in `remove` or `remove_if` at load time
(`ConfigError`).
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
from ts_char_types import CharAction as CharAction
from ts_char_types import CharKind as CharKind
from ts_char_types import CharPreset as CharPreset
from ts_char_types import CharRules as CharRules
from ts_chars import PRESET_ACTIONS
from ts_consistency_rules import CapitalizationRules as CapitalizationRules
from ts_consistency_rules import CheckAction as CheckAction
from ts_consistency_rules import ConsistencyCheck as ConsistencyCheck
from ts_consistency_rules import ConsistencyRules as ConsistencyRules
from ts_consistency_rules import (
    default_consistency_rules,
    parse_capitalization_section,
    parse_consistency_section,
)
from ts_errors import ConfigError
from ts_fields import is_protected_key
from ts_health_rules import GenreRules as GenreRules
from ts_health_rules import HealthRules as HealthRules
from ts_health_rules import parse_genre_rules, parse_health_rules
from ts_naming_rules import NamingRules as NamingRules
from ts_naming_rules import parse_naming_rules

#: Supported `rules.toml` schema version.
SCHEMA_VERSION: Final = 1
#: Environment variable naming the XDG config directory.
CONFIG_ENV: Final = "XDG_CONFIG_HOME"
#: Environment variable naming the user's home directory.
HOME_ENV: Final = "HOME"
#: Default config folder relative to the home directory.
HOME_CONFIG_DIR: Final = Path(".config")
#: Relative path inside the config root for tagsmith's default rules file.
RULES_RELATIVE_PATH: Final = Path("tagsmith") / "rules.toml"
#: Upper bound on `rules.toml` size so reading an unintended large file fails fast.
MAX_RULES_BYTES: Final = 1024 * 1024
#: Field patterns kept by default when no `rules.toml` is configured.
DEFAULT_KEEP_FIELDS: Final[tuple[str, ...]] = (
    "TXXX:MusicBrainz *",
    "UFID:http://musicbrainz.org",
)

#: Allowed top-level TOML keys. `art` and `identify` are sibling halves' tables
#: (accepted here and ignored); `health` and `genres` are parsed for `tagsmith health`
#: and also left out of the tag-cleaning digest so changing them never perturbs album
#: tag runs.
_TOP_LEVEL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "schema",
        "fields",
        "characters",
        "consistency",
        "capitalization",
        "art",
        "health",
        "genres",
        "naming",
        "identify",
    }
)
#: Allowed keys inside `[fields]`.
_FIELDS_KEYS: Final[frozenset[str]] = frozenset({"keep", "remove", "remove_if"})
#: Allowed keys inside each `[[fields.remove_if]]` table.
_REMOVE_IF_KEYS: Final[frozenset[str]] = frozenset({"key", "pattern"})

#: Accepted TOML spellings for `CharPreset` (spec underscores and enum hyphens).
_PRESET_MAP: Final[dict[str, CharPreset]] = {
    "keys_only": CharPreset.KEYS_ONLY,
    "keys-only": CharPreset.KEYS_ONLY,
    "keys_and_accents": CharPreset.KEYS_AND_ACCENTS,
    "keys-and-accents": CharPreset.KEYS_AND_ACCENTS,
    "mac_keyboard": CharPreset.MAC_KEYBOARD,
    "mac-keyboard": CharPreset.MAC_KEYBOARD,
}

#: Accepted TOML keys for `CharKind` inside `[characters]`.
_KIND_KEY_MAP: Final[dict[str, CharKind]] = {
    "compatibility": CharKind.COMPATIBILITY,
    "curly_quotes": CharKind.CURLY_QUOTES,
    "curly-quotes": CharKind.CURLY_QUOTES,
    "dashes_ellipsis": CharKind.DASHES_ELLIPSIS,
    "dashes-ellipsis": CharKind.DASHES_ELLIPSIS,
    "invisible": CharKind.INVISIBLE,
    "accents": CharKind.ACCENTS,
}

#: Safe non-mutating character rules used when no `[characters]` table or file exists.
_REPORT_ONLY_CHARS: Final = CharRules(
    preset=CharPreset.KEYS_ONLY,
    actions={kind: CharAction.REPORT for kind in CharKind},
    keep_values=frozenset(),
)


@dataclass(frozen=True)
class RemoveIfRule:
    """Conditional field-removal rule matching a canonical key and value regex."""

    key: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class FieldRules:
    """Resolved immutable field-filtering rules from `[fields]`."""

    keep: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()
    remove_if: tuple[RemoveIfRule, ...] = ()


@dataclass(frozen=True)
class Rules:
    """Complete validated ruleset with its canonical SHA-256 `digest`."""

    schema: int
    fields: FieldRules
    characters: CharRules
    digest: str
    consistency: ConsistencyRules = field(default_factory=default_consistency_rules)
    capitalization: CapitalizationRules = field(default_factory=CapitalizationRules)
    health: HealthRules = field(default_factory=HealthRules)
    genres: GenreRules = field(default_factory=GenreRules)
    naming: NamingRules = field(default_factory=NamingRules)


def _compute_digest(
    schema: int,
    fields: FieldRules,
    characters: CharRules,
    consistency: ConsistencyRules,
    capitalization: CapitalizationRules,
    naming: NamingRules = NamingRules(),
) -> str:
    """Compute a deterministic SHA-256 hex digest over the normalized ruleset."""
    payload: dict[str, object] = {
        "schema": schema,
        "fields": {
            "keep": list(fields.keep),
            "remove": list(fields.remove),
            "remove_if": [
                {"key": rule.key, "pattern": rule.pattern.pattern}
                for rule in fields.remove_if
            ],
        },
        "characters": {
            "preset": characters.preset.value,
            "actions": {
                kind.value: characters.actions[kind].value for kind in CharKind
            },
            "keep_values": sorted(characters.keep_values),
        },
        "consistency": {
            "actions": {
                check.value: consistency.actions[check].value
                for check in ConsistencyCheck
            },
            "rename_tracks": consistency.rename_tracks,
        },
        "capitalization": {"exceptions": sorted(capitalization.exceptions)},
    }
    if naming != NamingRules():
        payload["naming"] = {
            "track_filename": naming.track_filename,
            "album_folder": naming.album_folder,
            "artist_folder": naming.artist_folder,
            "disc_folder": naming.disc_folder,
            "compilation_artist": naming.compilation_artist,
            "fold_typable": naming.fold_typable,
        }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def default_rules_path(environ: Mapping[str, str]) -> Path:
    """Return the default `rules.toml` path from *environ* (`XDG_CONFIG_HOME` or `HOME`).

    Ignores relative or empty ``XDG_CONFIG_HOME`` values per the XDG Base Directory
    convention so the resolved path never depends on the working directory.
    """
    config = environ.get(CONFIG_ENV, "")
    if config and Path(config).is_absolute():
        return Path(config) / RULES_RELATIVE_PATH
    home = environ.get(HOME_ENV)
    base = Path(home) if home else Path.home()
    return base / HOME_CONFIG_DIR / RULES_RELATIVE_PATH


def default_rules() -> Rules:
    """Return built-in safe rules: keep MusicBrainz IDs, no removals, report-only chars."""
    return _build_rules(
        FieldRules(keep=DEFAULT_KEEP_FIELDS),
        _REPORT_ONLY_CHARS,
        default_consistency_rules(),
        CapitalizationRules(),
        HealthRules(),
        GenreRules(),
        NamingRules(),
    )


def _build_rules(
    fields: FieldRules,
    characters: CharRules,
    consistency: ConsistencyRules,
    capitalization: CapitalizationRules,
    health: HealthRules,
    genres: GenreRules,
    naming: NamingRules,
) -> Rules:
    """Assemble a schema-1 `Rules` whose digest covers the tag-cleaning sections."""
    return Rules(
        schema=SCHEMA_VERSION,
        fields=fields,
        characters=characters,
        digest=_compute_digest(
            SCHEMA_VERSION, fields, characters, consistency, capitalization, naming
        ),
        consistency=consistency,
        capitalization=capitalization,
        health=health,
        genres=genres,
        naming=naming,
    )


def _validate_pattern(raw: object, context: str, *, forbid_protected: bool) -> str:
    """Validate one field key pattern and optionally reject hard-protected frames."""
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"{context} must be a non-empty string")
    if "*" in raw[:-1]:
        raise ConfigError(f"{context} wildcard '*' is only allowed at the end: {raw!r}")
    if forbid_protected and is_protected_key(raw):
        raise ConfigError(f"cannot target hard-protected frame in {context}: {raw!r}")
    return raw


def _parse_key_list(
    table: Mapping[str, object], name: str, *, forbid_protected: bool
) -> tuple[str, ...]:
    """Validate a `[fields].<name>` list of canonical key patterns."""
    raw = table.get(name)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"[fields].{name} must be a list of strings")
    return tuple(
        _validate_pattern(item, f"[fields].{name}", forbid_protected=forbid_protected)
        for item in raw
    )


def _parse_remove_if(table: Mapping[str, object]) -> tuple[RemoveIfRule, ...]:
    """Validate and compile `[[fields.remove_if]]` regex entries."""
    raw = table.get("remove_if")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError("[fields].remove_if must be a list of tables")
    parsed: list[RemoveIfRule] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ConfigError("each [[fields.remove_if]] entry must be a table")
        extra = set(entry) - _REMOVE_IF_KEYS
        if extra or not _REMOVE_IF_KEYS.issubset(entry):
            raise ConfigError(
                "each [[fields.remove_if]] entry must have only 'key' and 'pattern'"
            )
        key = _validate_pattern(
            entry["key"], "[[fields.remove_if]].key", forbid_protected=True
        )
        raw_pattern = entry["pattern"]
        if not isinstance(raw_pattern, str) or not raw_pattern:
            raise ConfigError(
                f"[[fields.remove_if]].pattern for {key!r} must be a non-empty string"
            )
        try:
            compiled = re.compile(raw_pattern)
        except re.error as err:
            raise ConfigError(
                f"invalid regex in [[fields.remove_if]] for {key!r}: {err}"
            ) from err
        parsed.append(RemoveIfRule(key=key, pattern=compiled))
    return tuple(parsed)


def _parse_fields(raw: object) -> FieldRules:
    """Validate the optional `[fields]` table."""
    if raw is None:
        return FieldRules()
    if not isinstance(raw, dict):
        raise ConfigError("[fields] must be a table")
    unknown = set(raw) - _FIELDS_KEYS
    if unknown:
        raise ConfigError(f"unknown keys in [fields]: {sorted(unknown)}")
    return FieldRules(
        keep=_parse_key_list(raw, "keep", forbid_protected=False),
        remove=_parse_key_list(raw, "remove", forbid_protected=True),
        remove_if=_parse_remove_if(raw),
    )


def _parse_characters(raw: object) -> CharRules:
    """Validate the optional `[characters]` table."""
    if raw is None:
        return _REPORT_ONLY_CHARS
    if not isinstance(raw, dict):
        raise ConfigError("[characters] must be a table")
    allowed = {"preset", "keep_values", *_KIND_KEY_MAP}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"unknown keys in [characters]: {sorted(unknown)}")

    raw_preset = raw.get("preset", "keys_only")
    if not isinstance(raw_preset, str) or raw_preset not in _PRESET_MAP:
        raise ConfigError(f"unknown [characters].preset: {raw_preset!r}")
    preset = _PRESET_MAP[raw_preset]

    actions = dict(PRESET_ACTIONS[preset])
    seen_kinds: set[CharKind] = set()
    for key, kind in _KIND_KEY_MAP.items():
        if key not in raw:
            continue
        if kind in seen_kinds:
            raise ConfigError(f"duplicate [characters] key for {kind.value!r}")
        seen_kinds.add(kind)
        raw_action = raw[key]
        if not isinstance(raw_action, str):
            raise ConfigError(f"[characters].{key} must be a string")
        try:
            actions[kind] = CharAction(raw_action)
        except ValueError as err:
            raise ConfigError(
                f"invalid action {raw_action!r} for [characters].{key}"
            ) from err

    raw_keep = raw.get("keep_values", [])
    if not isinstance(raw_keep, list) or not all(
        isinstance(item, str) for item in raw_keep
    ):
        raise ConfigError("[characters].keep_values must be a list of strings")
    return CharRules(preset=preset, actions=actions, keep_values=frozenset(raw_keep))


# fuzz-target
def parse_rules(text: str) -> Rules:
    """Parse and validate TOML *text* into an immutable `Rules` object.

    Raises `ConfigError` on invalid TOML syntax, unsupported schema versions, unknown
    keys, invalid regexes, any attempt to name a hard-protected frame in `remove`
    or `remove_if`, or an invalid `[consistency]` or `[capitalization]` table.
    """
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as err:
        raise ConfigError(f"invalid rules TOML: {err}") from err

    unknown = set(doc) - _TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(f"unknown top-level keys in rules.toml: {sorted(unknown)}")

    schema = doc.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise ConfigError(f"rules.toml requires schema = {SCHEMA_VERSION}")

    return _build_rules(
        _parse_fields(doc.get("fields")),
        _parse_characters(doc.get("characters")),
        parse_consistency_section(doc.get("consistency")),
        parse_capitalization_section(doc.get("capitalization")),
        parse_health_rules(doc.get("health")),
        parse_genre_rules(doc.get("genres")),
        parse_naming_rules(doc.get("naming")),
    )


def read_rules_text(path: Path | None, environ: Mapping[str, str]) -> str | None:
    """Return the rules file's text from explicit *path* or the default XDG path.

    None when *path* is None and the default file does not exist. Raises `ConfigError`
    when an explicit *path* is missing, or on any unreadable, oversized, or non-UTF-8
    file. Shared by the tag half (`load_rules`) and the art half.
    """
    target = default_rules_path(environ) if path is None else path
    try:
        data = ak_files.read_regular(target, MAX_RULES_BYTES + 1)
    except FileNotFoundError as err:
        if path is None:
            return None
        raise ConfigError(f"rules file not found: {target}") from err
    except OSError as err:
        raise ConfigError(f"cannot read rules file {target}: {err}") from err
    if len(data) > MAX_RULES_BYTES:
        raise ConfigError(
            f"rules file {target} exceeds maximum size of {MAX_RULES_BYTES} bytes"
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise ConfigError(f"rules file is not valid UTF-8: {target}") from err


def load_rules(path: Path | None, environ: Mapping[str, str]) -> Rules:
    """Load `Rules` from explicit *path* or the default XDG path from *environ*.

    When *path* is None and the default file does not exist, returns `default_rules()`.
    When *path* is explicit and missing, or on any unreadable/oversized/invalid file,
    raises `ConfigError`.
    """
    text = read_rules_text(path, environ)
    return default_rules() if text is None else parse_rules(text)
