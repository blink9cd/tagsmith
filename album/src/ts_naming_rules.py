"""`[naming]` schema and validation for tagsmith's `rules.toml`.

Defines the immutable `NamingRules` dataclass and `parse_naming_rules` called by
`ts_rules.parse_rules`. Omitting `[naming]` yields backward-compatible defaults.
Pure: no I/O; every invalid value raises `ConfigError`.
"""

from __future__ import annotations

import re
import string
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ts_errors import ConfigError

#: Maximum numeric width allowed inside a naming template format spec.
_MAX_FORMAT_WIDTH: Final = 64
#: Literal filename characters disallowed in naming templates (besides path separators).
_ILLEGAL_LITERAL_CHARS: Final[frozenset[str]] = frozenset(':*?"<>|')

#: Default track filename template (preserves dynamic width on 100+ track albums).
DEFAULT_TRACK_FILENAME: Final = "{track:02d} - {artist} - {title}.mp3"
#: Default album folder template.
DEFAULT_ALBUM_FOLDER: Final = "{album}"
#: Default artist folder template.
DEFAULT_ARTIST_FOLDER: Final = "{artist}"
#: Default disc subfolder template.
DEFAULT_DISC_FOLDER: Final = "Disc {disc}"
#: Default compilation album-artist value (matched case-insensitively).
DEFAULT_COMPILATION_ARTIST: Final = "Various Artists"
#: Default setting for folding untypable characters in filenames and folder names.
DEFAULT_FOLD_TYPABLE: Final = True

#: Allowed keys inside `[naming]`.
_NAMING_KEYS: Final[frozenset[str]] = frozenset(
    {
        "track_filename",
        "album_folder",
        "artist_folder",
        "disc_folder",
        "compilation_artist",
        "fold_typable",
    }
)
#: Allowed plain placeholder names per template key.
_TEMPLATE_FIELDS: Final[dict[str, frozenset[str]]] = {
    "track_filename": frozenset(
        {
            "artist",
            "album_artist",
            "album",
            "title",
            "track",
            "disc",
            "disc_total",
            "year",
        }
    ),
    "album_folder": frozenset({"album", "artist", "album_artist", "year"}),
    "artist_folder": frozenset({"artist", "album_artist"}),
    "disc_folder": frozenset({"disc", "disc_total"}),
}
#: Dummy field values used to validate format-string templates at config load time.
_DUMMY_FIELDS: Final[dict[str, object]] = {
    "artist": "Artist",
    "album_artist": "Artist",
    "album": "Album",
    "title": "Title",
    "track": 1,
    "disc": 1,
    "disc_total": 1,
    "year": "2024",
}


@dataclass(frozen=True)
class NamingRules:
    """Resolved immutable naming templates and options from `[naming]`."""

    track_filename: str = DEFAULT_TRACK_FILENAME
    album_folder: str = DEFAULT_ALBUM_FOLDER
    artist_folder: str = DEFAULT_ARTIST_FOLDER
    disc_folder: str = DEFAULT_DISC_FOLDER
    compilation_artist: str = DEFAULT_COMPILATION_ARTIST
    fold_typable: bool = DEFAULT_FOLD_TYPABLE


def _parse_non_empty_str(table: Mapping[str, object], key: str, default: str) -> str:
    """Return an optional non-empty string from *table*, raising `ConfigError` otherwise."""
    if key not in table:
        return default
    val = table[key]
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(f"[naming].{key} must be a non-empty string")
    return val


def _parse_bool(table: Mapping[str, object], key: str, default: bool) -> bool:
    """Return an optional boolean from *table*, raising `ConfigError` otherwise."""
    if key not in table:
        return default
    val = table[key]
    if not isinstance(val, bool):
        raise ConfigError(f"[naming].{key} must be true or false")
    return val


def _has_illegal_filename_char(text: str) -> bool:
    """Return True when *text* contains an ASCII control or illegal filename char."""
    return any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or ch in _ILLEGAL_LITERAL_CHARS for ch in text
    )


def _validate_template(template: str, key: str) -> None:
    """Validate format syntax, placeholders, and path safety for one naming template."""
    if "/" in template or "\\" in template or ".." in template:
        raise ConfigError(
            f"[naming].{key} cannot contain path separators or '..': {template!r}"
        )
    allowed = _TEMPLATE_FIELDS[key]
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as err:
        raise ConfigError(f"invalid [naming].{key} template: {err}") from err
    for literal, field_name, format_spec, conversion in parsed:
        if _has_illegal_filename_char(literal):
            raise ConfigError(
                f"illegal filename character in [naming].{key}: {template!r}"
            )
        if conversion is not None:
            raise ConfigError(
                f"conversion flag not allowed in [naming].{key}: {template!r}"
            )
        if field_name is not None and field_name not in allowed:
            raise ConfigError(f"invalid placeholder {{{field_name}}} in [naming].{key}")
        if format_spec:
            if "{" in format_spec or "}" in format_spec:
                raise ConfigError(
                    f"nested format spec not allowed in [naming].{key}: {template!r}"
                )
            if _has_illegal_filename_char(format_spec):
                raise ConfigError(
                    f"illegal character in format spec for [naming].{key}: {template!r}"
                )
            if any(
                int(digits) > _MAX_FORMAT_WIDTH
                for digits in re.findall(r"\d+", format_spec)
            ):
                raise ConfigError(
                    f"format width exceeds {_MAX_FORMAT_WIDTH} in [naming].{key}: "
                    f"{template!r}"
                )
    dummy = {name: _DUMMY_FIELDS[name] for name in allowed}
    try:
        rendered = template.format(**dummy)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError) as err:
        raise ConfigError(f"invalid [naming].{key} template: {err}") from err
    if key == "track_filename":
        if not template.lower().endswith(".mp3"):
            raise ConfigError("[naming].track_filename must end with '.mp3'")
        if not rendered[:-4].strip():
            raise ConfigError(
                "[naming].track_filename must have a non-empty stem before '.mp3'"
            )


# fuzz-target
def parse_naming_rules(raw: object) -> NamingRules:
    """Validate the raw `[naming]` table (None when omitted) into `NamingRules`."""
    if raw is None:
        return NamingRules()
    if not isinstance(raw, dict):
        raise ConfigError("[naming] must be a table")
    unknown = set(raw) - _NAMING_KEYS
    if unknown:
        raise ConfigError(f"unknown keys in [naming]: {sorted(unknown)}")

    track_filename = _parse_non_empty_str(raw, "track_filename", DEFAULT_TRACK_FILENAME)
    album_folder = _parse_non_empty_str(raw, "album_folder", DEFAULT_ALBUM_FOLDER)
    artist_folder = _parse_non_empty_str(raw, "artist_folder", DEFAULT_ARTIST_FOLDER)
    disc_folder = _parse_non_empty_str(raw, "disc_folder", DEFAULT_DISC_FOLDER)
    compilation_artist = _parse_non_empty_str(
        raw, "compilation_artist", DEFAULT_COMPILATION_ARTIST
    )
    fold_typable = _parse_bool(raw, "fold_typable", DEFAULT_FOLD_TYPABLE)

    _validate_template(track_filename, "track_filename")
    _validate_template(album_folder, "album_folder")
    _validate_template(artist_folder, "artist_folder")
    _validate_template(disc_folder, "disc_folder")

    return NamingRules(
        track_filename=track_filename,
        album_folder=album_folder,
        artist_folder=artist_folder,
        disc_folder=disc_folder,
        compilation_artist=compilation_artist,
        fold_typable=fold_typable,
    )
