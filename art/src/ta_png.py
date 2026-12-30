"""A PNG chunk reader that finds metadata chunks, without decoding.

Text (`tEXt`, `zTXt`, `iTXt`), EXIF (`eXIf`), and the modification time (`tIME`) are
metadata; the color profile (`iCCP`) and everything that draws the image are not.
CRCs are not checked here: Pillow checks them when the image is decoded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import PngStructureError

_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"
#: Length, type, and CRC around each chunk's data.
_OVERHEAD: Final = 12
#: The PNG specification's largest chunk length.
_MAX_LENGTH: Final = 2**31 - 1
#: Maximum chunks allowed in one PNG stream.
_MAX_CHUNKS: Final = 4096
#: Chunks the lossless strip removes.
METADATA_CHUNKS: Final = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"})


@dataclass(frozen=True)
class Chunk:
    """One chunk: its four-letter type, the offset of its length field, its data length."""

    kind: bytes
    offset: int
    length: int


# fuzz-target
def read_chunks(data: bytes) -> tuple[Chunk, ...]:
    """Return *data*'s chunks up to and including `IEND`."""
    if not data.startswith(_SIGNATURE):
        raise PngStructureError("not a PNG: no signature")
    chunks: list[Chunk] = []
    pos = len(_SIGNATURE)
    while True:
        if pos + 8 > len(data):
            raise PngStructureError("PNG ends before IEND")
        length = int.from_bytes(data[pos : pos + 4], "big")
        kind = bytes(data[pos + 4 : pos + 8])
        if not kind.isalpha():
            raise PngStructureError(f"PNG: chunk at byte {pos} has no letter type")
        if length > _MAX_LENGTH or pos + _OVERHEAD + length > len(data):
            raise PngStructureError(f"PNG: chunk at byte {pos} overruns the file")
        if len(chunks) >= _MAX_CHUNKS:
            raise PngStructureError(f"PNG exceeds maximum chunk count ({_MAX_CHUNKS})")
        chunks.append(Chunk(kind, pos, length))
        pos += _OVERHEAD + length
        if kind == b"IEND":
            return tuple(chunks)


def has_png_metadata(data: bytes) -> bool:
    """True when any chunk is a metadata chunk."""
    return any(chunk.kind in METADATA_CHUNKS for chunk in read_chunks(data))
