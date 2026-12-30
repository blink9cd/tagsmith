"""A JPEG marker-segment reader that finds metadata segments, without decoding.

Reads from the start-of-image marker to the start-of-scan segment. A metadata segment
is any comment (COM) or application segment except the three that carry how the image
is drawn: JFIF without a thumbnail (APP0), the ICC color profile (APP2), and Adobe's
color transform (APP14). EXIF and XMP (APP1), IPTC (APP13), JFXX thumbnails (APP0),
and the rest are metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import JpegStructureError

_MARKER: Final = 0xFF
_SOI: Final = 0xD8
_EOI: Final = 0xD9
_SOS: Final = 0xDA
_COM: Final = 0xFE
_APP0: Final = 0xE0
_APP2: Final = 0xE2
_APP14: Final = 0xEE
_APP15: Final = 0xEF
#: Markers that stand alone, with no length: TEM and the restart markers.
_STANDALONE: Final = frozenset({0x01, *range(0xD0, 0xD8)})
#: How many payload bytes a `Segment` keeps: enough for JFIF's thumbnail size fields.
_ID_BYTES: Final = 14
#: JFIF's thumbnail width and height bytes within the APP0 payload.
_JFIF_THUMB: Final = slice(12, 14)
#: A reader bound: no real JPEG has this many segments before its scan.
_MAX_SEGMENTS: Final = 4096


@dataclass(frozen=True)
class Segment:
    """One marker segment: marker byte, offset of its 0xFF, length field, first bytes."""

    marker: int
    offset: int
    length: int
    identifier: bytes


def _next_marker(data: bytes, pos: int) -> tuple[int, int]:
    """Return (marker, position after it) for the marker at *pos*, skipping fill bytes."""
    if pos >= len(data) or data[pos] != _MARKER:
        raise JpegStructureError(f"JPEG: expected a marker at byte {pos}")
    while pos < len(data) and data[pos] == _MARKER:
        pos += 1
    if pos >= len(data):
        raise JpegStructureError("JPEG ends inside a marker")
    return data[pos], pos + 1


# fuzz-target
def read_segments(data: bytes) -> tuple[Segment, ...]:
    """Return *data*'s marker segments up to and including start-of-scan."""
    if data[:2] != bytes([_MARKER, _SOI]):
        raise JpegStructureError("not a JPEG: no start-of-image marker")
    segments: list[Segment] = []
    pos = 2
    seen = 0
    while seen < _MAX_SEGMENTS:
        seen += 1
        start = pos
        marker, pos = _next_marker(data, pos)
        if marker in _STANDALONE:
            continue
        if marker in (_EOI, _SOI, 0x00):
            raise JpegStructureError(
                f"JPEG: marker {marker:#04x} before the image data"
            )
        if pos + 2 > len(data):
            raise JpegStructureError("JPEG ends inside a segment length")
        length = int.from_bytes(data[pos : pos + 2], "big")
        if length < 2 or pos + length > len(data):
            raise JpegStructureError(f"JPEG: segment at byte {start} overruns the file")
        payload = data[pos + 2 : pos + length]
        segments.append(Segment(marker, start, length, bytes(payload[:_ID_BYTES])))
        pos += length
        if marker == _SOS:
            return tuple(segments)
    raise JpegStructureError(
        f"JPEG: more than {_MAX_SEGMENTS} segments before the scan"
    )


def is_metadata(segment: Segment) -> bool:
    """True for a segment the lossless strip removes."""
    marker, ident = segment.marker, segment.identifier
    if marker == _COM:
        return True
    if not _APP0 <= marker <= _APP15:
        return False
    if marker == _APP0:
        return (
            not ident.startswith(b"JFIF\x00")
            or len(ident) < _ID_BYTES
            or any(ident[_JFIF_THUMB])
        )
    if marker == _APP2:
        return not ident.startswith(b"ICC_PROFILE\x00")
    if marker == _APP14:
        return not ident.startswith(b"Adobe")
    return True


def has_jpeg_metadata(data: bytes) -> bool:
    """True when any segment before the scan is metadata."""
    return any(is_metadata(segment) for segment in read_segments(data))
