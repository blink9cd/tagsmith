"""Canonical ID3 frame keys, hard-protected frame guard, and field rule evaluation.

Maps mutagen ID3v2 frames to deterministic canonical keys (`TENC`, `TXXX:<desc>`,
`COMM:<lang>:<desc>`, `PRIV:<owner>`, `WXXX:<desc>`, `UFID:<owner>`, `GEOB:<desc>`),
enforces the hard-protected frame set (including the gain frames: `TXXX:MP3GAIN_*`,
`TXXX:REPLAYGAIN_*`, and APE `MP3GAIN_*` and `REPLAYGAIN_*`), evaluates each frame
against a parsed `Rules` policy, and detects duplicate core date/genre frames
(`DUPLICATE:<frame>`). Pure: no I/O, no printing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from mutagen.id3 import ID3

if TYPE_CHECKING:  # pragma: no cover - static type-checking import only
    from ts_rules import RemoveIfRule, Rules

#: Hard-protected ID3v2 frame IDs that field rules may never remove (D5).
PROTECTED_FRAMES: Final[frozenset[str]] = frozenset(
    {
        "TIT2",
        "TPE1",
        "TPE2",
        "TALB",
        "TRCK",
        "TPOS",
        "TDRC",
        "TYER",
        "TDAT",
        "TCON",
        "TCMP",
        "TSOA",
        "TSOP",
        "TSO2",
        "TSOT",
        "USLT",
        "SYLT",
        "APIC",
    }
)

#: Keyed frame IDs whose canonical key is `<frame_id>:<desc>`.
_DESC_KEYED_FRAMES: Final[frozenset[str]] = frozenset({"TXXX", "WXXX", "GEOB"})
#: Keyed frame IDs whose canonical key is `<frame_id>:<owner>`.
_OWNER_KEYED_FRAMES: Final[frozenset[str]] = frozenset({"PRIV", "UFID"})
#: Case-insensitive prefixes for hard-protected gain frames (ID3 TXXX and APE):
#: MP3Gain's undo and min/max data and the ReplayGain values MP3Gain, foobar2000,
#: rsgain, and beets write. All are measured from the audio and costly to regenerate.
GAIN_PREFIXES: Final[tuple[str, ...]] = (
    "TXXX:MP3GAIN_",
    "MP3GAIN_",
    "APE:MP3GAIN_",
    "TXXX:REPLAYGAIN_",
    "REPLAYGAIN_",
    "APE:REPLAYGAIN_",
)
#: Shorthand rule key that matches every `COMM:<lang>:<desc>` frame.
_COMM_SHORTHAND: Final = "COMM"
#: Legacy ID3v2.3 date frame IDs flagged as duplicates when `TDRC` is also present.
_LEGACY_DATE_FRAMES: Final[tuple[str, ...]] = ("TYER", "TDAT")
#: Prefix used for read-only duplicate core frame notices.
_DUPLICATE_PREFIX: Final = "DUPLICATE:"
#: Canonical Picard MusicBrainz ID frame keys kept by default unless explicitly
#: matched by `[fields].remove` or `[fields].remove_if` (not hard-protected).
PICARD_MBID_KEYS: Final[frozenset[str]] = frozenset(
    {
        "UFID:http://musicbrainz.org",
        "TXXX:MusicBrainz Album Id",
        "TXXX:MusicBrainz Artist Id",
        "TXXX:MusicBrainz Album Artist Id",
        "TXXX:MusicBrainz Release Group Id",
        "TXXX:MusicBrainz Release Track Id",
    }
)


class FieldAction(StrEnum):
    """Disposition assigned to an ID3 frame by the field rules evaluator."""

    KEEP = "keep"
    REMOVE = "remove"
    REMOVE_IF = "remove_if"
    UNRULED = "unruled"
    PROTECTED = "protected"


@dataclass(frozen=True)
class FieldFinding:
    """One evaluated ID3 frame or duplicate-core notice on a track."""

    key: str
    action: FieldAction
    sample: str
    duplicate: bool = False


def is_protected_key(key: str) -> bool:
    """Return whether *key* names or broadly matches a hard-protected frame (D5).

    Protects every frame ID in `PROTECTED_FRAMES` (bare, keyed, or wildcard-prefix
    patterns matching one, such as ``*`` or ``TIT*``), plus case-insensitive gain keys
    (`GAIN_PREFIXES`: ``TXXX:MP3GAIN_*``, ``TXXX:REPLAYGAIN_*``, and their APE forms).
    Broad globs for keyed non-protected families (such as ``TXXX:*``) return False so
    rules can load; individual gain frames are still caught here during evaluation.
    """
    head = key.split(":", 1)[0].upper()
    if head in PROTECTED_FRAMES:
        return True
    if head.endswith("*"):
        prefix = head[:-1]
        if any(frame.startswith(prefix) for frame in PROTECTED_FRAMES):
            return True
    upper = key.upper()
    return any(upper.startswith(prefix) for prefix in GAIN_PREFIXES)


def canonical_frame_key(frame_id: str, frame: object) -> str:
    """Return the deterministic canonical key for mutagen *frame_id* and *frame*.

    Simple frames return their 4-character frame ID. Keyed frames normalize to
    ``TXXX:<desc>``, ``COMM:<lang>:<desc>``, ``PRIV:<owner>``, ``WXXX:<desc>``,
    ``UFID:<owner>``, and ``GEOB:<desc>``.
    """
    raw_id = getattr(frame, "FrameID", None)
    base = raw_id if isinstance(raw_id, str) and raw_id else frame_id.split(":", 1)[0]
    if base == _COMM_SHORTHAND:
        lang = str(getattr(frame, "lang", ""))
        desc = str(getattr(frame, "desc", ""))
        return f"COMM:{lang}:{desc}"
    if base in _DESC_KEYED_FRAMES:
        desc = str(getattr(frame, "desc", ""))
        return f"{base}:{desc}"
    if base in _OWNER_KEYED_FRAMES:
        owner = str(getattr(frame, "owner", ""))
        return f"{base}:{owner}"
    return base


def frame_sample_text(frame: object) -> str:
    """Extract a deterministic string representation of *frame*'s value.

    Text frames join list entries with ``"; "``; URL frames return ``url``; binary
    frames report ``"<N bytes>"``; unrecognized frames return an empty string.
    """
    text = getattr(frame, "text", None)
    if text is not None:
        if isinstance(text, str):
            return text
        if isinstance(text, (list, tuple)):
            return "; ".join(str(item) for item in text)
        return str(text)
    url = getattr(frame, "url", None)
    if isinstance(url, str):
        return url
    data = getattr(frame, "data", None)
    if isinstance(data, (bytes, bytearray)):
        return f"<{len(data)} bytes>"
    return ""


def _matches_pattern(pattern: str, key: str) -> bool:
    """Return whether rule *pattern* matches canonical frame *key*."""
    if pattern == key:
        return True
    if pattern == _COMM_SHORTHAND and key.startswith(f"{_COMM_SHORTHAND}:"):
        return True
    if pattern.endswith("*"):
        return key.startswith(pattern[:-1])
    return False


def _matches_any(patterns: Sequence[str], key: str) -> bool:
    """Return whether any pattern in *patterns* matches *key*."""
    return any(_matches_pattern(pattern, key) for pattern in patterns)


def _matches_remove_if(rules: Sequence[RemoveIfRule], key: str, sample: str) -> bool:
    """Return whether any `RemoveIfRule` matches *key* and *sample*."""
    return any(
        _matches_pattern(rule.key, key) and rule.pattern.search(sample) is not None
        for rule in rules
    )


def detect_duplicate_core(id3: ID3) -> tuple[FieldFinding, ...]:
    """Return read-only ``DUPLICATE:<frame>`` notices for duplicate core date/genre tags.

    Reports legacy ``TYER``/``TDAT`` frames coexisting with ``TDRC``, and ``TCON``
    frames carrying multiple genre entries (which mutagen merges into ``TCON.text``).
    """
    notices: list[FieldFinding] = []
    if "TDRC" in id3:
        for legacy_id in _LEGACY_DATE_FRAMES:
            if legacy_id in id3:
                notices.append(
                    FieldFinding(
                        key=f"{_DUPLICATE_PREFIX}{legacy_id}",
                        action=FieldAction.PROTECTED,
                        sample=frame_sample_text(id3[legacy_id]),
                        duplicate=True,
                    )
                )
    tcon_frames = id3.getall("TCON")
    if len(tcon_frames) == 1:
        tcon_text = getattr(tcon_frames[0], "text", None)
        if isinstance(tcon_text, list) and len(tcon_text) > 1:
            notices.append(
                FieldFinding(
                    key=f"{_DUPLICATE_PREFIX}TCON",
                    action=FieldAction.PROTECTED,
                    sample=frame_sample_text(tcon_frames[0]),
                    duplicate=True,
                )
            )
    return tuple(notices)


def evaluate_fields(id3: ID3, rules: Rules) -> tuple[FieldFinding, ...]:
    """Evaluate every frame in *id3* against *rules*, plus duplicate core notices.

    Precedence: hard-protected frames (`is_protected_key`) always evaluate to
    `FieldAction.PROTECTED` before any rule is checked so globs like ``TXXX:*`` can
    never strip ``TXXX:MP3GAIN_*`` or ``TXXX:REPLAYGAIN_*``. Among non-protected
    frames, ``keep`` beats ``remove`` and ``remove_if``; `PICARD_MBID_KEYS` default to
    `FieldAction.KEEP` when no removal rule matches; other unmatched frames evaluate to
    `FieldAction.UNRULED`.
    """
    findings: list[FieldFinding] = []
    for frame_id, frame in sorted(
        id3.items(), key=lambda pair: canonical_frame_key(pair[0], pair[1])
    ):
        key = canonical_frame_key(frame_id, frame)
        sample = frame_sample_text(frame)
        if is_protected_key(key):
            action = FieldAction.PROTECTED
        elif _matches_any(rules.fields.keep, key):
            action = FieldAction.KEEP
        elif _matches_any(rules.fields.remove, key):
            action = FieldAction.REMOVE
        elif _matches_remove_if(rules.fields.remove_if, key, sample):
            action = FieldAction.REMOVE_IF
        elif key in PICARD_MBID_KEYS:
            action = FieldAction.KEEP
        else:
            action = FieldAction.UNRULED
        findings.append(FieldFinding(key=key, action=action, sample=sample))
    findings.extend(detect_duplicate_core(id3))
    return tuple(findings)
