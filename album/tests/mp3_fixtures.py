"""Synthetic MP3 builders shared by the Entry 1B consistency, apply, and undo tests.

Every track is one silent MPEG frame wrapped in an optional ID3v2 tag (written by
`mutagen`) and an optional raw tail (APEv2 and/or ID3v1 bytes), so a test controls each
byte range `ts_tag_slice` partitions. Nothing here touches anything outside the
temporary folders the tests create. Importers put `src/` on `sys.path` first.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from mutagen.id3 import ID3, Frames

import ts_records as tr
import ts_rules as tru
import ts_tag_slice as tts

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
AUDIO_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: APEv2 header/footer flags: the tag has a header, and this block is the header.
_APE_HAS_HEADER: Final = 0x80000000
_APE_IS_HEADER: Final = 0x20000000
#: Rules that remove `TENC` and fix every deterministic check, title case and renames
#: included.
FULL_FIX_RULES: Final = """
schema = 1

[fields]
remove = ["TENC"]

[consistency]
capitalization = "fix"
rename_tracks = true
"""
#: Rules that fix every deterministic check but never rename a file.
FIX_NO_RENAME_RULES: Final = """
schema = 1

[consistency]
filenames = "report"
"""
#: An Entry 1A rules file: no `[consistency]`, so every Entry 1B check reports.
ENTRY_1A_RULES: Final = """
schema = 1

[fields]
remove = ["TENC"]

[characters]
preset = "keys_only"
"""


def rules(text: str) -> tru.Rules:
    """Parse rules TOML *text*."""
    return tru.parse_rules(text)


def ape_tail(items: Sequence[tuple[str, bytes]]) -> bytes:
    """Build an APEv2 tag (header, *items*, footer) holding each (key, value)."""
    body = b"".join(
        struct.pack("<II", len(value), 0) + key.encode("ascii") + b"\x00" + value
        for key, value in items
    )
    size = len(body) + 32

    def block(flags: int) -> bytes:
        """Pack one APEv2 header or footer block."""
        return struct.pack(
            "<8sIIII8s", b"APETAGEX", 2000, size, len(items), flags, bytes(8)
        )

    return block(_APE_HAS_HEADER | _APE_IS_HEADER) + body + block(_APE_HAS_HEADER)


def id3v1_tail(title: str = "Old Title") -> bytes:
    """Build a 128-byte ID3v1 tag carrying *title*."""
    return b"TAG" + title.encode("ascii").ljust(30, b"\x00") + bytes(95)


def write_mp3(
    path: Path,
    frames: Mapping[str, str | Sequence[str]] | None = None,
    *,
    tail: bytes = b"",
    v2_version: int = 4,
    audio: bytes = AUDIO_FRAME,
) -> Path:
    """Write a synthetic MP3 at *path* with text *frames* (id to value) and *tail*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio)
    if frames:
        id3 = ID3()
        for frame_id, value in frames.items():
            text = [value] if isinstance(value, str) else list(value)
            id3.add(Frames[frame_id](encoding=3, text=text))
        id3.save(path, v2_version=v2_version, v23_sep=None)
    if tail:
        with path.open("ab") as handle:
            handle.write(tail)
    return path


def before_for(path: Path) -> tr.TrackBefore:
    """Build a `TrackBefore` matching *path*'s current bytes."""
    sliced = tts.slice_mp3(path)
    head_len = sliced.head_end
    tail_len = sliced.file_size - sliced.tail_start
    return tr.TrackBefore(
        file_sha256_before=sliced.file_sha256,
        audio_sha256=sliced.audio_sha256,
        head_len=head_len,
        tail_len=tail_len,
        head_backup="tags/t.id3v2" if head_len else None,
        tail_backup="tags/t.tail" if tail_len else None,
    )


def load_id3(path: Path) -> ID3:
    """Load *path*'s ID3v2 tag untranslated, as the production code reads it."""
    return ID3(path, translate=False, load_v1=False)


def text_of(path: Path, frame_id: str) -> list[str] | None:
    """Return *frame_id*'s text values in *path*, or None when the frame is absent."""
    frames = load_id3(path).getall(frame_id)
    return [str(value) for value in frames[0].text] if frames else None
