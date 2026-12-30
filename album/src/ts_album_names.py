"""Track filename and folder-name checks for tagsmith's album consistency.

Builds the default track name `{track:0{width}d} - {artist} - {title}.mp3` (no disc prefix),
sanitizes each name part (folding every untypable character kind and replacing
filesystem-unsafe characters), and compares names on disk with it. Names are always
built from fully folded, typable text: the per-kind `[characters]` actions govern tag
values only, and only a `keep_values` entry stays unfolded in a name. Folder
names are only ever noticed, never moved. `ts_album_checks` runs these as its
`filenames` check and re-exports the public helpers. Pure: no I/O.
"""

from __future__ import annotations

import re
import string
import unicodedata
from collections.abc import Sequence, Set
from typing import Final, NamedTuple, Protocol

from ts_char_types import CharAction, CharRules
from ts_chars import classify_and_fold
from ts_consistency_rules import CheckAction
from ts_naming_rules import DEFAULT_TRACK_FILENAME, NamingRules

#: Default naming rules used when callers omit *naming*.
DEFAULT_NAMING: Final = NamingRules()
#: String template fields supported by `[naming]` templates.
_STRING_FIELDS: Final[frozenset[str]] = frozenset(
    {"artist", "album_artist", "album", "title", "year"}
)

#: Smallest zero-padded width for track numbers and filename prefixes.
MIN_TRACK_WIDTH: Final = 2
#: Track filename suffix.
TRACK_SUFFIX: Final = ".mp3"
#: Longest filename common filesystems accept, in UTF-8 bytes.
MAX_NAME_BYTES: Final = 255

#: A colon used as a subtitle separator becomes a spaced hyphen.
_SPACED_COLON: Final = re.compile(r"\s*:\s+")
#: Path separators and the remaining colons and pipes become a hyphen.
_HYPHENATED: Final = re.compile(r"[/\\:|]")
#: Wildcards, quotes and angle brackets carry no meaning in a name and are removed.
_REMOVED: Final = re.compile(r'[*?"<>]')
#: ASCII control characters become a space, then whitespace collapses.
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")


class NamedTrack(Protocol):
    """The track fields the name checks read (a `TrackTagSnapshot` satisfies it)."""

    @property
    def rel_path(self) -> str:
        """Track path relative to the album folder."""

    @property
    def filename(self) -> str:
        """Track filename on disk."""

    @property
    def artist(self) -> str:
        """Display artist (`TPE1`)."""

    @property
    def title(self) -> str:
        """Track title (`TIT2`)."""


class NameFinding(NamedTuple):
    """One name-check result; `after is None` marks it a read-only notice.

    `message_names_before` is True when *message* already names *before* itself, so a
    renderer must not append it again.
    """

    rel_path: str | None
    before: str
    after: str | None
    action: CheckAction
    message: str
    message_names_before: bool = False


def _name_rules(char_rules: CharRules) -> CharRules:
    """Return *char_rules* with every kind set to `fix`, keeping its `keep_values`.

    A name typed at a keyboard must not hold a character the policy merely reports or
    ignores in a tag value, or a typable name on disk would be "fixed" to an untypable one.
    """
    actions = dict.fromkeys(char_rules.actions, CharAction.FIX)
    return CharRules(char_rules.preset, actions, char_rules.keep_values)


def track_width(total: int) -> int:
    """Return the zero-padded width for a disc with *total* tracks (at least 2)."""
    return max(MIN_TRACK_WIDTH, len(str(total)))


# fuzz-target
def sanitize_filename_part(
    text: str, char_rules: CharRules, *, fold_typable: bool = True
) -> str:
    r"""Return *text* safe for one filename part.

    When *fold_typable* is True (default), folds every untypable character kind,
    whatever its `[characters]` action (unless the value is in `keep_values`).
    Always hyphenates `/ \ : |`, removes `* ? " < >`, turns control characters
    into spaces and collapses whitespace.
    """
    folded = text
    if fold_typable and text not in char_rules.keep_values:
        folded, _ = classify_and_fold(text, _name_rules(char_rules))
    cleaned = _CONTROL.sub(" ", folded)
    cleaned = _SPACED_COLON.sub(" - ", cleaned)
    cleaned = _HYPHENATED.sub("-", cleaned)
    cleaned = _REMOVED.sub("", cleaned)
    return " ".join(cleaned.split())


def _template_string_fields(template: str) -> tuple[str, ...]:
    """Return the unique string placeholder names referenced in *template*."""
    seen: list[str] = []
    for _lit, field_name, _spec, _conv in string.Formatter().parse(template):
        if field_name in _STRING_FIELDS and field_name not in seen:
            seen.append(field_name)
    return tuple(seen)


def expected_track_filename(
    track_num: int,
    width: int,
    artist: str,
    title: str,
    char_rules: CharRules,
    *,
    naming: NamingRules = DEFAULT_NAMING,
    album_artist: str = "",
    album: str = "",
    disc: int = 1,
    disc_total: int = 1,
    year: str = "",
) -> str:
    """Return the expected track filename from *naming* (default with dynamic *width*).

    When `naming.track_filename` is the default template, preserves dynamic *width*
    (e.g. `001` on 100+ track albums); otherwise renders the configured template.
    *width* must be at least 2 and *track_num* positive.
    """
    if width < MIN_TRACK_WIDTH or track_num < 1:
        raise ValueError(f"need width >= {MIN_TRACK_WIDTH} and a positive track number")
    fold = naming.fold_typable
    if naming.track_filename == DEFAULT_TRACK_FILENAME:
        safe_artist = sanitize_filename_part(artist, char_rules, fold_typable=fold)
        safe_title = sanitize_filename_part(title, char_rules, fold_typable=fold)
        return f"{track_num:0{width}d} - {safe_artist} - {safe_title}{TRACK_SUFFIX}"
    return naming.track_filename.format(
        artist=sanitize_filename_part(artist, char_rules, fold_typable=fold),
        album_artist=sanitize_filename_part(
            album_artist, char_rules, fold_typable=fold
        ),
        album=sanitize_filename_part(album, char_rules, fold_typable=fold),
        title=sanitize_filename_part(title, char_rules, fold_typable=fold),
        track=track_num,
        disc=disc,
        disc_total=disc_total,
        year=sanitize_filename_part(year, char_rules, fold_typable=fold),
    )


def _notice(
    rel_path: str | None, before: str, message: str, *, names_before: bool = False
) -> NameFinding:
    """Build a read-only notice: no target, always `report`."""
    return NameFinding(
        rel_path, before, None, CheckAction.REPORT, message, names_before
    )


def _has_untypable(name: str, char_rules: CharRules) -> bool:
    """Return True when *name* is not kept and holds an untypable character of any kind.

    A value in `keep_values` is exempt, as `inspect_text_value` exempts it.
    Once sanitized, a name keeps only characters that have no fold.
    """
    if name in char_rules.keep_values:
        return False
    return bool(classify_and_fold(name, _name_rules(char_rules))[1])


def _keeps_untypable(parts: Sequence[str], char_rules: CharRules) -> bool:
    """Return True when a part outside `keep_values` keeps untypables once sanitized."""
    return any(
        _has_untypable(sanitize_filename_part(part, char_rules), char_rules)
        for part in parts
        if part not in char_rules.keep_values
    )


def _nfc(name: str) -> str:
    """Return *name* in Unicode normalization form NFC."""
    return unicodedata.normalize("NFC", name)


def check_track_filename(
    track: NamedTrack,
    track_num: int,
    width: int,
    rename: CheckAction,
    char_rules: CharRules,
    *,
    naming: NamingRules = DEFAULT_NAMING,
    album_artist: str = "",
    album: str = "",
    disc: int = 1,
    disc_total: int = 1,
    year: str = "",
) -> list[NameFinding]:
    """Compare one track's filename with its expected name and note residual untypables.

    *rename* is the action a mismatch carries: `fix` only when the caller has both
    `filenames = "fix"` and `rename_tracks`. A referenced tag part that sanitizes to
    nothing, or an expected name over `MAX_NAME_BYTES`, yields a notice instead of a
    target.
    """
    field_values = {
        "artist": track.artist,
        "album_artist": album_artist,
        "album": album,
        "title": track.title,
        "year": year,
    }
    used_fields = _template_string_fields(naming.track_filename)
    parts = tuple(field_values[name] for name in used_fields)
    fold = naming.fold_typable
    if not all(
        sanitize_filename_part(part, char_rules, fold_typable=fold) for part in parts
    ):
        message = (
            "no filename: artist or title is empty"
            if naming.track_filename == DEFAULT_TRACK_FILENAME
            else "no filename: required tag field is empty"
        )
        return [_notice(track.rel_path, track.filename, message)]
    expected = expected_track_filename(
        track_num,
        width,
        track.artist,
        track.title,
        char_rules,
        naming=naming,
        album_artist=album_artist,
        album=album,
        disc=disc,
        disc_total=disc_total,
        year=year,
    )
    if len(expected.encode("utf-8")) > MAX_NAME_BYTES:
        message = f"expected filename exceeds {MAX_NAME_BYTES} UTF-8 bytes: {expected}"
        return [_notice(track.rel_path, track.filename, message)]
    found = []
    # An NFD filesystem hands back decomposed names; compare NFC forms.
    if _nfc(track.filename) != _nfc(expected):
        message = f"filename should be {expected}"
        found.append(
            NameFinding(track.rel_path, track.filename, expected, rename, message)
        )
    if fold and _keeps_untypable(parts, char_rules):
        message = "filename keeps untypable characters"
        found.append(_notice(track.rel_path, expected, message))
    return found


def _album_folder_notice(
    album_dir_name: str,
    albums: Set[str],
    char_rules: CharRules,
    naming: NamingRules = DEFAULT_NAMING,
    *,
    artist: str = "",
    album_artist: str = "",
    year: str = "",
) -> list[NameFinding]:
    """Compare the album folder with the configured `album_folder` template."""
    (album,) = albums
    if not album:
        return []
    raw_fields = {
        "album": album,
        "artist": artist,
        "album_artist": album_artist,
        "year": year,
    }
    used_fields = _template_string_fields(naming.album_folder)
    if any(name != "album" and not raw_fields[name] for name in used_fields):
        return []
    fold = naming.fold_typable
    sanitized = {
        name: sanitize_filename_part(value, char_rules, fold_typable=fold)
        for name, value in raw_fields.items()
    }
    empty_fields = [name for name in used_fields if not sanitized[name]]
    if empty_fields:
        if empty_fields == ["album"]:
            message = (
                f"album folder unchecked: TALB {album!r} has no usable folder name"
            )
        else:
            missing = ", ".join(empty_fields)
            message = f"album folder unchecked: {missing} has no usable folder name"
        return [_notice(None, album_dir_name, message)]
    expected = naming.album_folder.format(**sanitized)
    if _nfc(expected) == _nfc(album_dir_name):
        return []
    message = (
        f'album folder "{album_dir_name}" differs from TALB; expected "{expected}"'
    )
    return [_notice(None, album_dir_name, message, names_before=True)]


def check_folder_names(
    album_dir_name: str,
    artist_dir_name: str | None,
    albums: Set[str],
    char_rules: CharRules,
    *,
    naming: NamingRules = DEFAULT_NAMING,
    artist: str = "",
    album_artist: str = "",
    year: str = "",
) -> list[NameFinding]:
    """Note folder names that differ from `album_folder` or hold untypable characters.

    *albums* is the set of `TALB` values across the album's tracks; the folder is
    compared only when they agree on one non-empty value. A folder name in
    `keep_values` (or when `naming.fold_typable` is False) is never noticed for
    untypable characters.
    """
    found = (
        []
        if len(albums) != 1
        else _album_folder_notice(
            album_dir_name,
            albums,
            char_rules,
            naming,
            artist=artist,
            album_artist=album_artist,
            year=year,
        )
    )
    if naming.fold_typable:
        for label, name in (("album", album_dir_name), ("artist", artist_dir_name)):
            if name is not None and _has_untypable(name, char_rules):
                message = f"{label} folder has untypable characters"
                found.append(_notice(None, name, message))
    return found
