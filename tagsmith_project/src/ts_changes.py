"""Plain-English change lines, shared by the album, art, and fix tools.

An apply records what it did to a track as ID3 frame keys, `repr`-quoted values, and
terse notices. `format_tag_changes` and `format_art_changes` turn those into the lines a
person reads, and `format_off_square` words how far a cover is from square. A string no
rule here recognizes is kept as it is, so a new notice still shows.

Every returned line is printable: a control, invisible, or surrogate character is
spelled as its escape, so a stray one in a tag can neither break a line nor stop a
record from being written as UTF-8. Pure, and it imports only the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, Protocol

#: ID3 frame ID to its friendly label; a frame not listed is shown by its own key.
FRAME_LABELS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "TIT2": "Title",
        "TPE1": "Artist",
        "TALB": "Album",
        "TPE2": "Album Artist",
        "TCON": "Genre",
        "TDRC": "Year",
        "TYER": "Year",
        "TRCK": "Track",
        "TPOS": "Disc",
        "TCMP": "Compilation",
        "COMM": "Comment",
        "TENC": "Encoded by",
        "TSSE": "Encoder",
        "TCOM": "Composer",
        "TBPM": "BPM",
        "TPUB": "Publisher",
        "TCOP": "Copyright",
        "WOAR": "URL",
        "WXXX": "URL",
    }
)

#: One `repr`-quoted string holding only the escapes `repr` writes, so decoding a match
#: cannot fail.
_ESCAPE: Final = (
    r"""\\(?:[\\'"nrt]|x[0-9a-f]{2}|u[0-9a-f]{4}|U00(?:0[0-9a-f]|10)[0-9a-f]{4})"""
)
_ESCAPED: Final = re.compile(_ESCAPE)
_QUOTED: Final = rf"""(?:'(?:[^'\\]|{_ESCAPE})*'|"(?:[^"\\]|{_ESCAPE})*")"""
#: A canonical frame key: a frame ID, or one with a suffix (``COMM:<lang>:<desc>``). The
#: suffix is tried last and never starts with a space, so ``TDRC: 2001`` is ID and value.
_KEY: Final = r"(?P<key>[A-Z][A-Z0-9]{3}(?::(?! ).*?)??)"
#: ``<key>: 'before' -> 'after'``, as `ts_consistency.FrameUpdate.describe` words it.
_UPDATE: Final = re.compile(
    rf"{_KEY}: (?P<before>{_QUOTED}) -> (?P<after>{_QUOTED})", re.DOTALL
)
#: ``<key>: removed (was 'before')``, from the same place.
_CLEARED: Final = re.compile(rf"{_KEY}: removed \(was (?P<before>{_QUOTED})\)", re.S)
#: ``<key>: <anything else>``, as the tag-version fix words its frame writes.
_FRAME_NOTE: Final = re.compile(rf"{_KEY}: (?P<note>.*)", re.DOTALL)
#: ``ID3v2.3 -> ID3v2.4``.
_UPGRADE: Final = re.compile(r"(ID3v[0-9]+\.[0-9]+) -> (ID3v[0-9]+\.[0-9]+)")
#: The tag-version fix's removal of the pre-2.4 year frame. `TDRC` holds the year then,
#: and shares its label, so a bare "Year: removed" would say the year was lost.
_OLD_YEAR_REMOVED: Final = "TYER: removed"
_OLD_YEAR_LINE: Final = f"{FRAME_LABELS['TYER']}: removed (old TYER frame)"
#: How a done rename, and a dry run's planned one, start in the recorded changes.
_RENAME_NOTES: Final = ("renamed to ", "rename to ")
#: What separates a recorded rename from the folder sync failure noted after it.
_NOTE_SEPARATOR: Final = "; "

_SIMPLE_ESCAPES: Final[Mapping[str, str]] = MappingProxyType(
    {"\\": "\\", "'": "'", '"': '"', "n": "\n", "r": "\r", "t": "\t"}
)

_EXTRA_PICTURES: Final = re.compile(r"removed ([0-9]+) extra picture\(s\)")
_ART_LINES: Final[Mapping[str, str]] = MappingProxyType(
    {"metadata stripped": "cover metadata stripped"}
)


class CharChangeLike(Protocol):
    """One folded text value (the album tool's `CharChange` fits)."""

    @property
    def frame_key(self) -> str:
        """Canonical key of the frame that held the value."""

    @property
    def before(self) -> str:
        """The value before the fold."""

    @property
    def after(self) -> str:
        """The value after it."""


def _printable(text: str) -> str:
    """Return *text* with each unprintable character spelled as its escape."""
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _decode_escape(match: re.Match[str]) -> str:
    """Return the character one matched `repr` escape stands for."""
    code = match[0][1:]
    return _SIMPLE_ESCAPES.get(code) or chr(int(code[1:], 16))


def _unquote(quoted: str) -> str:
    """Return the string a `_QUOTED` match is the `repr` of."""
    return _ESCAPED.sub(_decode_escape, quoted[1:-1])


def _label(key: str) -> str:
    """Return canonical frame *key*'s friendly label, or *key* when it has none.

    A description is kept in parentheses, since a track may hold several comments or
    URLs; a comment's language code is not.
    """
    frame_id, _, suffix = key.partition(":")
    label = FRAME_LABELS.get(frame_id)
    if label is None:
        return key
    description = suffix.partition(":")[2] if frame_id == "COMM" else suffix
    return f"{label} ({description})" if description else label


def _value_change(key: str, before: str, after: str) -> str:
    """Return the line for frame *key* going from *before* to *after*."""
    return f'{_label(key)}: "{before}" → "{after}"'


def _consistency_line(change: str) -> str:
    """Return one recorded consistency *change* in plain English."""
    if change == _OLD_YEAR_REMOVED:
        return _OLD_YEAR_LINE
    if match := _UPDATE.fullmatch(change):
        return _value_change(
            match["key"], _unquote(match["before"]), _unquote(match["after"])
        )
    if match := _CLEARED.fullmatch(change):
        return f'{_label(match["key"])}: removed (was "{_unquote(match["before"])}")'
    if match := _FRAME_NOTE.fullmatch(change):
        return f"{_label(match['key'])}: {match['note']}"
    return _UPGRADE.sub(r"\1 → \2", change) if _UPGRADE.fullmatch(change) else change


def _rename_line(change: str, renamed_to: str) -> str | None:
    """Return the line for *change* when it records the rename to *renamed_to*."""
    for start in _RENAME_NOTES:
        note = change.removeprefix(f"{start}{renamed_to}")
        if note != change and (not note or note.startswith(_NOTE_SEPARATOR)):
            return f"Renamed to {_file_name(renamed_to)}{note}"
    return None


def _file_name(path: str) -> str:
    """Return the last part of album-relative POSIX *path*."""
    return path.rpartition("/")[2]


# fuzz-target
def format_tag_changes(
    removed_frames: Sequence[str],
    char_changes: Sequence[CharChangeLike],
    consistency_changes: Sequence[str],
    renamed_to: str | None = None,
) -> tuple[str, ...]:
    """Return one plain-English line per tag change an album apply recorded.

    The arguments are the outcome's fields of the same names. *renamed_to* is where a
    rename put the track (album-relative; only its filename is shown). The apply notes
    that rename in *consistency_changes* too, so the two become one line, which keeps
    any folder sync failure noted with it.
    """
    lines = [f"Removed {_label(key)}" for key in removed_frames]
    lines += [_value_change(c.frame_key, c.before, c.after) for c in char_changes]
    rename_noted = False
    for change in consistency_changes:
        renamed = None if renamed_to is None else _rename_line(change, renamed_to)
        rename_noted = rename_noted or renamed is not None
        lines.append(_consistency_line(change) if renamed is None else renamed)
    if renamed_to is not None and not rename_noted:
        lines.append(f"Renamed to {_file_name(renamed_to)}")
    return tuple(_printable(line) for line in lines)


# fuzz-target
def format_art_changes(consistency_changes: Sequence[str]) -> tuple[str, ...]:
    """Return one plain-English line per art change an art apply recorded."""
    return tuple(
        _printable(
            _EXTRA_PICTURES.sub(r"removed \1 extra cover(s)", change)
            if _EXTRA_PICTURES.fullmatch(change)
            else _ART_LINES.get(change, change)
        )
        for change in consistency_changes
    )


def format_off_square(width: int, height: int) -> str | None:
    """Return how far *width* by *height* is from square, as ``"1%"`` or ``"<1%"``.

    The excess of the long side over the short one, as a percent of the short one,
    rounded half up in whole numbers so it matches the Dock window's own figure. None
    when the picture is square or a side is not positive.
    """
    short, long = sorted((width, height))
    if short <= 0 or short == long:
        return None
    excess = long - short
    if excess * 200 < short:  # under half a percent
        return "<1%"
    return f"{(excess * 200 + short) // (short * 2)}%"
