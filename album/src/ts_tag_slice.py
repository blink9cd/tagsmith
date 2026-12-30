"""Binary MP3 tag slicer and lossless splicer.

Partitions an MP3 byte stream into three contiguous ranges without loading the
audio payload into memory:

1. **Head** ``[0, head_end)``: zero or more stacked ID3v2 headers (including
   optional 10-byte ID3v2.4 footers when flags bit ``0x10`` is set).
2. **Audio payload** ``[head_end, tail_start)``: streamed and hashed in 64 KiB
   chunks (``audio_sha256``).
3. **Tail** ``[tail_start, file_size)``: optional ID3v1 (128 bytes at EOF)
   and/or APEv2 (32-byte ``APETAGEX`` footer before EOF or before ID3v1, plus
   optional 32-byte header when flags bit 31 is set).

`slice_mp3` returns all three with digests; `scan_sections` returns only the
boundaries (`TagSections`), never reading the audio, for inspection (ruling R27).
Malformed ID3v2 or APEv2 headers raise `TagSliceError`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import ts_located  # noqa: F401 - puts shared libraries on sys.path
from ak_files import open_regular
from ts_errors import TagSliceError

#: Streaming chunk size for audio hashing and splicing (64 KiB).
CHUNK_BYTES = 64 * 1024
#: Maximum raw head or tail tag section size read into memory (64 MiB).
MAX_TAG_SECTION_BYTES = 64 * 1024 * 1024
#: Creation mode for exclusively opened splice targets, narrowed by process umask.
_SPLICE_MODE = 0o666

_ID3V2_MAGIC = b"ID3"
_ID3V2_HEADER_SIZE = 10
_ID3V2_FOOTER_SIZE = 10
_ID3V2_FLAG_FOOTER = 0x10
_ID3V2_INVALID_VERSION = 0xFF
_SYNCSAFE_LIMIT = 0x80

_ID3V1_MAGIC = b"TAG"
_ID3V1_SIZE = 128

_APE_MAGIC = b"APETAGEX"
_APE_HEADER_SIZE = 32
_APE_FOOTER_SIZE = 32
_APE_FLAG_HAS_HEADER = 0x80000000


@dataclass(frozen=True)
class TagSections:
    """Byte boundaries and tag presence flags of an MP3, without any digest."""

    head_end: int
    tail_start: int
    file_size: int
    has_id3v2: bool
    has_id3v1: bool
    has_ape: bool


@dataclass(frozen=True)
class TagSlice(TagSections):
    """Byte boundaries, tag presence flags, and SHA-256 digests of an MP3."""

    audio_sha256: str
    file_sha256: str


def _parse_id3v2_header(header: bytes) -> int:
    """Validate a 10-byte ID3v2 header and return its total byte length."""
    major, minor, flags = header[3], header[4], header[5]
    if major == _ID3V2_INVALID_VERSION or minor == _ID3V2_INVALID_VERSION:
        raise TagSliceError(f"invalid ID3v2 version bytes: {major:#x}.{minor:#x}")
    size_bytes = header[6:10]
    if any(byte >= _SYNCSAFE_LIMIT for byte in size_bytes):
        raise TagSliceError("invalid ID3v2 syncsafe size byte (>= 0x80)")
    body_size = (
        (size_bytes[0] << 21)
        | (size_bytes[1] << 14)
        | (size_bytes[2] << 7)
        | size_bytes[3]
    )
    footer_size = _ID3V2_FOOTER_SIZE if (flags & _ID3V2_FLAG_FOOTER) else 0
    return _ID3V2_HEADER_SIZE + body_size + footer_size


def _scan_head(stream: BinaryIO, file_size: int) -> tuple[int, bool]:
    """Scan zero or more stacked ID3v2 headers from the start of *stream*."""
    offset = 0
    has_id3v2 = False
    while True:
        stream.seek(offset)
        header = stream.read(_ID3V2_HEADER_SIZE)
        if not header.startswith(_ID3V2_MAGIC):
            break
        if len(header) < _ID3V2_HEADER_SIZE:
            raise TagSliceError("truncated ID3v2 header")
        tag_len = _parse_id3v2_header(header)
        if offset + tag_len > file_size:
            raise TagSliceError("ID3v2 tag length exceeds file size")
        offset += tag_len
        has_id3v2 = True
    return offset, has_id3v2


def _scan_tail(
    stream: BinaryIO, head_end: int, file_size: int
) -> tuple[int, bool, bool]:
    """Scan optional ID3v1 and APEv2 tags from the end of *stream*."""
    tail_start = file_size
    has_id3v1 = False
    has_ape = False

    if tail_start - head_end >= _ID3V1_SIZE:
        stream.seek(tail_start - _ID3V1_SIZE)
        if stream.read(len(_ID3V1_MAGIC)) == _ID3V1_MAGIC:
            tail_start -= _ID3V1_SIZE
            has_id3v1 = True

    if tail_start - head_end >= _APE_FOOTER_SIZE:
        stream.seek(tail_start - _APE_FOOTER_SIZE)
        footer = stream.read(_APE_FOOTER_SIZE)
        if footer[: len(_APE_MAGIC)] == _APE_MAGIC:
            _version, ape_size, _items, flags = struct.unpack("<IIII", footer[8:24])
            if ape_size < _APE_FOOTER_SIZE:
                raise TagSliceError(f"malformed APEv2 tag size: {ape_size}")
            header_extra = _APE_HEADER_SIZE if (flags & _APE_FLAG_HAS_HEADER) else 0
            total_ape = ape_size + header_extra
            if total_ape > tail_start - head_end:
                raise TagSliceError("APEv2 tag length exceeds available payload")
            tail_start -= total_ape
            has_ape = True

    return tail_start, has_id3v1, has_ape


def _hash_stream(stream: BinaryIO, head_end: int, tail_start: int) -> tuple[str, str]:
    """Stream *stream* in 64 KiB chunks, returning ``(audio_sha256, file_sha256)``."""
    stream.seek(0)
    audio_hasher = hashlib.sha256()
    file_hasher = hashlib.sha256()
    pos = 0
    while chunk := stream.read(CHUNK_BYTES):
        file_hasher.update(chunk)
        end = pos + len(chunk)
        audio_start = max(pos, head_end)
        audio_end = min(end, tail_start)
        if audio_start < audio_end:
            audio_hasher.update(chunk[audio_start - pos : audio_end - pos])
        pos = end
    return audio_hasher.hexdigest(), file_hasher.hexdigest()


def _scan_stream(stream: BinaryIO, file_size: int) -> TagSections:
    """Find the tag sections of a seekable binary stream, reading only its tags."""
    head_end, has_id3v2 = _scan_head(stream, file_size)
    tail_start, has_id3v1, has_ape = _scan_tail(stream, head_end, file_size)
    return TagSections(
        head_end=head_end,
        tail_start=tail_start,
        file_size=file_size,
        has_id3v2=has_id3v2,
        has_id3v1=has_id3v1,
        has_ape=has_ape,
    )


def _slice_stream(stream: BinaryIO, file_size: int) -> TagSlice:
    """Slice a seekable binary stream of length *file_size* into a `TagSlice`."""
    sections = _scan_stream(stream, file_size)
    audio_sha256, file_sha256 = _hash_stream(
        stream, sections.head_end, sections.tail_start
    )
    return TagSlice(
        **dataclasses.asdict(sections),
        audio_sha256=audio_sha256,
        file_sha256=file_sha256,
    )


# fuzz-target
def slice_bytes(data: bytes) -> TagSlice:
    """Slice an in-memory MP3 byte string into head, audio, and tail sections."""
    return _slice_stream(io.BytesIO(data), len(data))


def slice_mp3(path: Path) -> TagSlice:
    """Slice an MP3 file at *path*, streaming audio in 64 KiB chunks."""
    with open_regular(path, "rb") as handle:
        file_size = handle.seek(0, os.SEEK_END)
        return _slice_stream(handle, file_size)


def scan_sections(path: Path) -> TagSections:
    """Find the tag sections of the MP3 at *path* without reading its audio (R27).

    Same boundaries and flags as `slice_mp3`, for inspection, which needs no
    digest; hashing stays on the write, verify and undo paths.
    """
    with open_regular(path, "rb") as handle:
        file_size = handle.seek(0, os.SEEK_END)
        return _scan_stream(handle, file_size)


def read_head_bytes(path: Path, info: TagSections) -> bytes:
    """Read the raw ID3v2 head bytes described by *info* from *path*."""
    if info.head_end == 0:
        return b""
    if info.head_end > MAX_TAG_SECTION_BYTES:
        raise TagSliceError(
            f"ID3v2 head size {info.head_end} exceeds limit {MAX_TAG_SECTION_BYTES}"
        )
    with open_regular(path, "rb") as handle:
        data = handle.read(info.head_end)
    if len(data) != info.head_end:
        raise TagSliceError(f"expected {info.head_end} head bytes, read {len(data)}")
    return data


def read_tail_bytes(path: Path, info: TagSections) -> bytes:
    """Read the raw APEv2/ID3v1 tail bytes described by *info* from *path*."""
    tail_len = info.file_size - info.tail_start
    if tail_len == 0:
        return b""
    if tail_len > MAX_TAG_SECTION_BYTES:
        raise TagSliceError(
            f"tail tag size {tail_len} exceeds limit {MAX_TAG_SECTION_BYTES}"
        )
    with open_regular(path, "rb") as handle:
        handle.seek(info.tail_start)
        data = handle.read(tail_len)
    if len(data) != tail_len:
        raise TagSliceError(f"expected {tail_len} tail bytes, read {len(data)}")
    return data


def splice_mp3(
    source: Path,
    info: TagSlice,
    head: bytes,
    tail: bytes,
    target: Path,
) -> str:
    """Stream ``[head] + [source audio] + [tail]`` to *target* and return its SHA-256."""
    audio_len = info.tail_start - info.head_end
    hasher = hashlib.sha256()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with open_regular(source, "rb") as src:
        fd = os.open(target, flags, _SPLICE_MODE)
        with os.fdopen(fd, "wb") as dst:
            if head:
                dst.write(head)
                hasher.update(head)
            src.seek(info.head_end)
            remaining = audio_len
            while remaining > 0:
                chunk = src.read(min(CHUNK_BYTES, remaining))
                if not chunk:
                    raise TagSliceError("source audio truncated during splice")
                dst.write(chunk)
                hasher.update(chunk)
                remaining -= len(chunk)
            if tail:
                dst.write(tail)
                hasher.update(tail)
            dst.flush()
            os.fsync(dst.fileno())
    return hasher.hexdigest()
