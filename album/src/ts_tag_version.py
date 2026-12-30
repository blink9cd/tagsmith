"""ID3v2.4 standardization planning and the APEv2 `MP3GAIN_*`/`REPLAYGAIN_*` tail filter.

`plan_tag_version` inspects an already-loaded ID3 tag (read with ``translate=False`` so
legacy v2.3 frames survive) plus the track's `TagSections` and raw tail bytes, and
returns an immutable `TagVersionPlan` describing what the `tag_versions` check would
change: the ID3v2.4 upgrade, `TYER`/`TDAT` consolidation into `TDRC`, duplicate `TCON`
values, the ID3v1 tail, and stray APEv2 items (neither `MP3GAIN_*` nor `REPLAYGAIN_*`).
It never mutates the tag and never writes; `ts_apply` executes a `fix` plan.

`filter_ape_tail` is a pure APEv2 parser and serializer that keeps only `MP3GAIN_*` and
`REPLAYGAIN_*` items, so MP3Gain's undo data and the ReplayGain values it writes beside
them (often their only copy) outlive the removal of every other legacy tail item.
Malformed APEv2 structure raises `TagSliceError`. Pure: no I/O.
"""

from __future__ import annotations

import datetime
import struct
from dataclasses import dataclass
from typing import Final, NamedTuple

from mutagen.id3 import ID3

from ts_consistency_rules import CheckAction
from ts_errors import TagSliceError
from ts_tag_slice import TagSections

#: Case-insensitive key prefixes of the APEv2 items MP3Gain writes and the filter keeps:
#: its undo and min/max data, and the ReplayGain gain and peak values.
KEPT_APE_KEY_PREFIXES: Final[tuple[str, ...]] = ("MP3GAIN_", "REPLAYGAIN_")

#: The kept prefixes as findings and change lines name them.
KEPT_APE_NAMES: Final = " and ".join(f"{prefix}*" for prefix in KEPT_APE_KEY_PREFIXES)
#: The kept prefixes as alternatives, for the finding that none is present.
_KEPT_APE_EITHER: Final = " or ".join(f"{prefix}*" for prefix in KEPT_APE_KEY_PREFIXES)

_TARGET_VERSION: Final = (2, 4)
_LEGACY_DATE_FRAMES: Final = ("TYER", "TDAT")
_YEAR_DIGITS: Final = 4
_DDMM_DIGITS: Final = 4

_ID3V1_SIZE: Final = 128
_APE_MAGIC: Final = b"APETAGEX"
_APE_BLOCK_SIZE: Final = 32
_APE_VERSION: Final = 2000
_APE_FLAG_HAS_HEADER: Final = 0x80000000
_APE_FLAG_IS_HEADER: Final = 0x20000000
_APE_BLOCK: Final = struct.Struct("<8sIIII8s")
_APE_ITEM_HEAD: Final = struct.Struct("<II")
#: Smallest possible item: 8-byte head, a one-byte key, and the key's NUL terminator.
_APE_MIN_ITEM_SIZE: Final = _APE_ITEM_HEAD.size + 2
#: APEv2 keys are printable ASCII (0x20 through 0x7E).
_APE_KEY_MIN_CHAR: Final = 0x20
_APE_KEY_MAX_CHAR: Final = 0x7E
#: APEv2 key length bounds, in characters (the NUL terminator not counted).
_APE_KEY_MIN_LEN: Final = 2
_APE_KEY_MAX_LEN: Final = 255


@dataclass(frozen=True)
class TagVersionPlan:
    """What the `tag_versions` check found, and what a `fix` would change.

    `consolidate_date` is the `TDRC` value to write (None: write none);
    `remove_legacy_date_frames` names the legacy frames to delete; `consolidate_genres` is
    the deduplicated `TCON` text (None: leave `TCON` alone); `filter_ape` means the APEv2
    tail must be replaced by `filter_ape_tail`'s output; `has_kept_ape` says that output
    is non-empty, so the integrator keeps an APEv2 tail at all.
    """

    needs_v24_upgrade: bool = False
    consolidate_date: str | None = None
    remove_legacy_date_frames: tuple[str, ...] = ()
    consolidate_genres: tuple[str, ...] | None = None
    strip_id3v1: bool = False
    filter_ape: bool = False
    has_kept_ape: bool = False
    findings: tuple[str, ...] = ()

    @property
    def needs_work(self) -> bool:
        """Return whether the check found anything to report or fix."""
        return bool(self.findings)


class _ApeItem(NamedTuple):
    """One parsed APEv2 item: its key, raw item flags, and raw value bytes."""

    key: str
    flags: int
    value: bytes


def is_kept_ape_key(key: str) -> bool:
    """Return whether APEv2 item *key* starts with `MP3GAIN_` or `REPLAYGAIN_`, any case."""
    upper = key.upper()
    return any(upper.startswith(prefix) for prefix in KEPT_APE_KEY_PREFIXES)


def _parse_key(area: bytes, start: int) -> tuple[str, int]:
    """Read a NUL-terminated printable-ASCII key at *start*; return it and its end.

    APEv2 keys are 2 to 255 characters of printable ASCII.
    """
    end = area.find(b"\x00", start)
    if end < 0:
        raise TagSliceError("APEv2 item key is not NUL-terminated")
    raw = area[start:end]
    if not _APE_KEY_MIN_LEN <= len(raw) <= _APE_KEY_MAX_LEN:
        raise TagSliceError(f"APEv2 item key length {len(raw)} is outside 2 to 255")
    if any(byte < _APE_KEY_MIN_CHAR or byte > _APE_KEY_MAX_CHAR for byte in raw):
        raise TagSliceError("APEv2 item key is not printable ASCII")
    return raw.decode("ascii"), end + 1


def _parse_items(area: bytes, count: int) -> list[_ApeItem]:
    """Parse exactly *count* items that must fill *area* with no bytes left over."""
    if count * _APE_MIN_ITEM_SIZE > len(area):
        raise TagSliceError(f"APEv2 item count {count} overruns the tag")
    items: list[_ApeItem] = []
    pos = 0
    for _ in range(count):
        if pos + _APE_ITEM_HEAD.size > len(area):
            raise TagSliceError("APEv2 item header overruns the tag")
        value_size, flags = _APE_ITEM_HEAD.unpack_from(area, pos)
        key, value_start = _parse_key(area, pos + _APE_ITEM_HEAD.size)
        pos = value_start + value_size
        if pos > len(area):
            raise TagSliceError(f"APEv2 item {key!r} value overruns the tag")
        items.append(_ApeItem(key, flags, area[value_start:pos]))
    if pos != len(area):
        raise TagSliceError("APEv2 items do not fill the tag's declared size")
    return items


def _parse_ape(data: bytes) -> list[_ApeItem]:
    """Parse a whole APEv2 tag (optional header, items, footer) filling *data* exactly."""
    if len(data) < _APE_BLOCK_SIZE:
        raise TagSliceError("APEv2 tag shorter than its footer")
    magic, _version, size, count, flags, _reserved = _APE_BLOCK.unpack_from(
        data, len(data) - _APE_BLOCK_SIZE
    )
    if magic != _APE_MAGIC:
        raise TagSliceError("APEv2 footer magic missing at the end of the tail")
    if size < _APE_BLOCK_SIZE:
        raise TagSliceError(f"malformed APEv2 tag size: {size}")
    header_size = _APE_BLOCK_SIZE if flags & _APE_FLAG_HAS_HEADER else 0
    if size + header_size != len(data):
        raise TagSliceError("APEv2 declared size does not match the tail length")
    if header_size and not data.startswith(_APE_MAGIC):
        raise TagSliceError("APEv2 header magic missing")
    return _parse_items(data[header_size : len(data) - _APE_BLOCK_SIZE], count)


def _serialize_ape(items: list[_ApeItem]) -> bytes:
    """Serialize *items* as a canonical APEv2 tag with both header and footer."""
    body = b"".join(
        _APE_ITEM_HEAD.pack(len(item.value), item.flags)
        + item.key.encode("ascii")
        + b"\x00"
        + item.value
        for item in items
    )
    size = len(body) + _APE_BLOCK_SIZE
    reserved = bytes(8)

    def block(flags: int) -> bytes:
        """Pack one header or footer block carrying *flags*."""
        return _APE_BLOCK.pack(
            _APE_MAGIC, _APE_VERSION, size, len(items), flags, reserved
        )

    header = block(_APE_FLAG_HAS_HEADER | _APE_FLAG_IS_HEADER)
    return header + body + block(_APE_FLAG_HAS_HEADER)


def _kept_items(ape_bytes: bytes) -> tuple[list[_ApeItem], int]:
    """Return the kept (`MP3GAIN_*`, `REPLAYGAIN_*`) items and the total item count."""
    if not ape_bytes:
        return [], 0
    items = _parse_ape(ape_bytes)
    return [item for item in items if is_kept_ape_key(item.key)], len(items)


# fuzz-target
def filter_ape_tail(ape_bytes: bytes) -> bytes:
    """Re-serialize APEv2 tag *ape_bytes* keeping only its `MP3GAIN_*`/`REPLAYGAIN_*` items.

    Contract: *ape_bytes* is exactly one APEv2 tag (optional header, items, footer) and
    nothing else; pass a `read_tail_bytes` tail through `ape_region` first, because a
    trailing ID3v1 block hides the footer and raises `TagSliceError`. Empty input
    returns ``b""``. The output is canonical (version 2000, header and footer, kept
    items in their original order with their flags and values), so filtering it again
    returns it unchanged. Returns ``b""`` when no such item exists.
    """
    kept, _total = _kept_items(ape_bytes)
    return _serialize_ape(kept) if kept else b""


def ape_region(slice_info: TagSections, tail_bytes: bytes) -> bytes:
    """Return just the APEv2 bytes of a `read_tail_bytes` *tail_bytes* (``b""`` if none).

    Drops the trailing 128-byte ID3v1 block when *slice_info* records one. Raises
    `TagSliceError` when *tail_bytes* is not the length *slice_info* describes.
    """
    if len(tail_bytes) != slice_info.file_size - slice_info.tail_start:
        raise TagSliceError("tail bytes do not match the slice's tail length")
    if not slice_info.has_ape:
        return b""
    return tail_bytes[:-_ID3V1_SIZE] if slice_info.has_id3v1 else tail_bytes


def _first_text(id3: ID3, frame_id: str) -> str | None:
    """Return the stripped first text value of *frame_id*, or None if absent or empty."""
    frames = id3.getall(frame_id)
    if not frames or not frames[0].text:
        return None
    return str(frames[0].text[0]).strip()


def _tdrc_from_legacy(year: str, ddmm: str | None) -> str:
    """Combine a validated `YYYY` *year* with `TDAT` *ddmm* when it is a real date."""
    if (
        ddmm is None
        or len(ddmm) != _DDMM_DIGITS
        or not (ddmm.isascii() and ddmm.isdigit())
    ):
        return year
    day, month = int(ddmm[:2]), int(ddmm[2:])
    try:
        return datetime.date(int(year), month, day).isoformat()
    except ValueError:
        return year


def _usable_year(id3: ID3) -> str | None:
    """Return `TYER`'s stripped text when it is a 4-digit year, else None."""
    year = _first_text(id3, "TYER")
    if (
        year is None
        or len(year) != _YEAR_DIGITS
        or not (year.isascii() and year.isdigit())
    ):
        return None
    return year


def _plan_dates_beside_tdrc(
    id3: ID3, tdrc: str, legacy: tuple[str, ...]
) -> tuple[str | None, list[str]]:
    """Plan legacy frames beside an existing `TDRC`: (upgraded TDRC or None, findings).

    A year-only `TDRC` agreeing with `TYER` takes `TDAT`'s month and day, so removing
    `TDAT` loses nothing; otherwise `TDRC` wins and the legacy frames are only dropped.
    """
    names = "/".join(legacy)
    year = _usable_year(id3)
    if year is not None and year == tdrc:
        date = _tdrc_from_legacy(year, _first_text(id3, "TDAT"))
        if date != tdrc:
            return date, [f"{names} consolidate into TDRC {date}"]
    if year is not None and year != tdrc[:_YEAR_DIGITS]:
        return None, [f"{names} disagree with TDRC {tdrc}: drop in favor of TDRC"]
    return None, [f"{names} redundant with TDRC: remove {names}"]


def _usable_tdrc(id3: ID3) -> str | None:
    """Return `TDRC`'s stripped text when it starts with a 4-digit year, else None.

    A blank or non-year `TDRC` counts as absent, so a valid `TYER` beside it is
    consolidated into a new `TDRC` instead of being dropped in its favor.
    """
    tdrc = _first_text(id3, "TDRC")
    year = tdrc[:_YEAR_DIGITS] if tdrc is not None else ""
    return (
        tdrc
        if len(year) == _YEAR_DIGITS and year.isascii() and year.isdigit()
        else None
    )


def _plan_dates(id3: ID3) -> tuple[str | None, tuple[str, ...], list[str]]:
    """Plan the `TYER`/`TDAT` to `TDRC` consolidation: (date, frames to remove, findings)."""
    legacy = tuple(fid for fid in _LEGACY_DATE_FRAMES if id3.getall(fid))
    if not legacy:
        return None, (), []
    names = "/".join(legacy)
    tdrc = _usable_tdrc(id3)
    if tdrc is not None:
        date, findings = _plan_dates_beside_tdrc(id3, tdrc, legacy)
        return date, legacy, findings
    year = _usable_year(id3)
    if year is None:
        return None, (), [f"{names} holds no usable year: cannot consolidate into TDRC"]
    date = _tdrc_from_legacy(year, _first_text(id3, "TDAT"))
    return date, legacy, [f"{names} consolidate into TDRC {date}"]


def _plan_genres(id3: ID3) -> tuple[tuple[str, ...] | None, list[str]]:
    """Plan duplicate `TCON` value removal, preserving first-seen order."""
    values = [str(value) for frame in id3.getall("TCON") for value in frame.text]
    unique = tuple(dict.fromkeys(values))
    if len(unique) == len(values):
        return None, []
    return unique, ["TCON holds duplicate genre values: deduplicate"]


def _plan_ape(
    slice_info: TagSections, tail_bytes: bytes
) -> tuple[bool, bool, list[str]]:
    """Plan the APEv2 tail: (filter_ape, has_kept_ape, findings)."""
    region = ape_region(slice_info, tail_bytes)
    if not region:
        return False, False, []
    kept, total = _kept_items(region)
    if kept and len(kept) == total:
        return False, True, []
    if kept:
        return True, True, [f"APEv2 tail holds other items: keep only {KEPT_APE_NAMES}"]
    return True, False, [f"APEv2 tail holds no {_KEPT_APE_EITHER} items: strip it"]


def plan_tag_version(
    id3: ID3, slice_info: TagSections, tail_bytes: bytes, action: CheckAction
) -> TagVersionPlan:
    """Plan the `tag_versions` check for one track without mutating *id3*.

    *tail_bytes* is the `read_tail_bytes` tail for *slice_info* (ID3v1 included).
    `IGNORE` returns an empty plan; `REPORT` and `FIX` return the same plan, and only the
    integrator decides whether to write it. Raises `TagSliceError` on a malformed APEv2
    tail or a tail whose length disagrees with *slice_info*.
    """
    if action is CheckAction.IGNORE:
        return TagVersionPlan()
    findings: list[str] = []
    major_minor = tuple(id3.version[:2])
    needs_upgrade = major_minor != _TARGET_VERSION
    if needs_upgrade:
        findings.append(
            f"ID3v{major_minor[0]}.{major_minor[1]} tag: upgrade to ID3v2.4"
        )
    date, remove, date_findings = _plan_dates(id3)
    genres, genre_findings = _plan_genres(id3)
    v1_findings = ["ID3v1 tail present: strip it"] if slice_info.has_id3v1 else []
    filter_ape, has_kept, ape_findings = _plan_ape(slice_info, tail_bytes)
    return TagVersionPlan(
        needs_v24_upgrade=needs_upgrade,
        consolidate_date=date,
        remove_legacy_date_frames=remove,
        consolidate_genres=genres,
        strip_id3v1=slice_info.has_id3v1,
        filter_ape=filter_ape,
        has_kept_ape=has_kept,
        findings=(
            *findings,
            *date_findings,
            *genre_findings,
            *v1_findings,
            *ape_findings,
        ),
    )
