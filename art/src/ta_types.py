"""Shared types, constants, and errors for the art half. Pure: no I/O.

Every art module imports its value types from here, so the parallel build lanes agree
on names and shapes before any of them is written.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Final, Protocol

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import bounded_fetch
import ts_inflate
from ts_errors import TagsmithError

#: The ID3 APIC picture type of a front cover.
FRONT_COVER: Final = 3
#: The ID3 APIC picture type "Other", which many taggers write for the cover.
OTHER_PICTURE: Final = 0
#: The EXIF tag number of Orientation, read by the strip and by the measuring code.
ORIENTATION_TAG: Final = 0x0112
#: Per-socket-operation timeout, in seconds, for every source call.
TIMEOUT_SECONDS: Final = 15.0
#: The most an API reply may be: `bounded_fetch`'s own body limit, derived once.
JSON_LIMIT_BYTES: Final = bounded_fetch.BODY_LIMIT_BYTES
#: The most a downloaded image may be: the largest picture tagsmith reads from a tag.
IMAGE_LIMIT_BYTES: Final = ts_inflate.MAX_PICTURE_BYTES
#: The most pixels an image may have, checked from its header before any decode.
MAX_DECODE_PIXELS: Final = 64_000_000


def sha256_hex(data: bytes) -> str:
    """Return *data*'s SHA-256 as hex: the one hash every art record names."""
    return hashlib.sha256(data).hexdigest()


class ImageFormat(StrEnum):
    """The two image formats the art half reads and writes."""

    JPEG = "jpeg"
    PNG = "png"


#: The APIC MIME type of each format.
MIME_TYPES: Final[Mapping[ImageFormat, str]] = MappingProxyType(
    {ImageFormat.JPEG: "image/jpeg", ImageFormat.PNG: "image/png"}
)
#: The sidecar and proposal file extension of each format.
EXTENSIONS: Final[Mapping[ImageFormat, str]] = MappingProxyType(
    {ImageFormat.JPEG: ".jpg", ImageFormat.PNG: ".png"}
)


@dataclass(frozen=True)
class ImageInfo:
    """A decoded image: format, size in pixels and bytes, and what it carries."""

    format: ImageFormat
    width: int
    height: int
    byte_size: int
    has_icc: bool
    has_metadata: bool

    @property
    def is_square(self) -> bool:
        """True when width equals height."""
        return self.width == self.height

    @property
    def short_side(self) -> int:
        """The shorter side in pixels."""
        return min(self.width, self.height)

    @property
    def long_side(self) -> int:
        """The longer side in pixels."""
        return max(self.width, self.height)

    @property
    def pixels(self) -> int:
        """Width times height."""
        return self.width * self.height


@dataclass(frozen=True)
class Picture:
    """One APIC frame: picture type, MIME type, description, and image bytes."""

    picture_type: int
    mime: str
    description: str
    data: bytes = field(repr=False)

    @property
    def sha256(self) -> str:
        """The image bytes' SHA-256, as hex."""
        return sha256_hex(self.data)

    @property
    def is_front_cover(self) -> bool:
        """True for picture type 3."""
        return self.picture_type == FRONT_COVER


@dataclass(frozen=True)
class TrackArt:
    """One track's pictures; `error` says why the track could not be read."""

    rel_path: str
    pictures: tuple[Picture, ...]
    error: str | None = None

    @property
    def front_covers(self) -> tuple[Picture, ...]:
        """The track's front covers; a lone picture typed Other stands in for one.

        Many taggers write the cover as type 0 (Other), so a track whose only picture
        is typed Other is taken to carry it as its cover.
        """
        fronts = tuple(p for p in self.pictures if p.is_front_cover)
        if fronts:
            return fronts
        lone = self.pictures[0] if len(self.pictures) == 1 else None
        return (lone,) if lone and lone.picture_type == OTHER_PICTURE else ()


@dataclass(frozen=True)
class Sidecar:
    """A sidecar image found beside the tracks: its file name and bytes."""

    name: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class AlbumTags:
    """The tags `find` queries with: album artist, album, year, and track count."""

    album_artist: str
    album: str
    year: int | None
    track_count: int


@dataclass(frozen=True)
class AlbumArt:
    """An album's tracks' pictures, its sidecars, and its query tags."""

    album: Path
    tracks: tuple[TrackArt, ...]
    sidecars: tuple[Sidecar, ...]
    tags: AlbumTags
    #: Names of sidecars that exist but cannot be trusted: a link, unreadable, too big.
    unusable_sidecars: tuple[str, ...] = ()


class CropKind(StrEnum):
    """How an image is made square."""

    NONE = "none"
    MIDPOINT = "midpoint"
    CENTER = "center"
    SPLIT = "split"


@dataclass(frozen=True)
class SquarePlan:
    """The crop box (left, top, right, bottom) and the square side it is resized to."""

    width: int
    height: int
    side: int
    box: tuple[int, int, int, int]
    kind: CropKind
    big_mismatch: bool


class SourceName(StrEnum):
    """The cover sources, named as `sources.toml` names them."""

    APPLE = "apple"
    CAA = "cover_art_archive"
    DISCOGS = "discogs"
    DEEZER = "deezer"


#: The order sources are asked in, and the last tie-break when ranking.
SOURCE_ORDER: Final = (
    SourceName.APPLE,
    SourceName.CAA,
    SourceName.DISCOGS,
    SourceName.DEEZER,
)
#: Each source's name as reports say it.
SOURCE_LABELS: Final[Mapping[SourceName, str]] = MappingProxyType(
    {
        SourceName.APPLE: "Apple",
        SourceName.CAA: "the Cover Art Archive",
        SourceName.DISCOGS: "Discogs",
        SourceName.DEEZER: "Deezer",
    }
)


@dataclass(frozen=True)
class Query:
    """Everything sent to a source: artist and album, with year and track count."""

    artist: str
    album: str
    year: int | None
    track_count: int


@dataclass(frozen=True)
class Candidate:
    """One cover a source offered, with the names it gave it."""

    source: SourceName
    artist: str
    album: str
    image_url: str
    year: int | None = None
    track_count: int | None = None


class MatchKind(StrEnum):
    """How a candidate's names match the tags."""

    EXACT = "exact"
    EDITION = "edition"


@dataclass(frozen=True)
class Measured:
    """A matched candidate, downloaded and measured."""

    candidate: Candidate
    kind: MatchKind
    info: ImageInfo
    data: bytes = field(repr=False)


class Secret:
    """A value that is never shown: no `repr`, `str`, or format reveals it."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        """Hold *value*."""
        self._value = value

    def reveal(self) -> str:
        """Return the value, for the one call that must send it."""
        return self._value

    def __repr__(self) -> str:
        """Hide the value."""
        return "Secret(<hidden>)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        """Compare by value, so configs holding the same token are equal."""
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        """Hash by value."""
        return hash(self._value)


class Fetch(Protocol):
    """The one network seam: GET *url* and return at most *limit* bytes."""

    def __call__(
        self, url: str, *, timeout: float, limit: int, headers: Mapping[str, str]
    ) -> bytes:
        """Return the body; raise `OSError` or `ValueError` on any failure."""


#: Run a program: argv, standard input, and timeout in, standard output back.
RunTool = Callable[[Sequence[str], bytes, float], bytes]
#: Find a program on PATH (`shutil.which`).
Which = Callable[[str], str | None]


class ArtError(TagsmithError):
    """Base of the art half's own errors."""


class SourceUnavailableError(ArtError):
    """A source could not be asked (network, refusal, an unreadable reply)."""


class ImageRefusedError(ArtError):
    """An image was refused: not https, too big, too many pixels, or undecodable."""


class JpegStructureError(ArtError):
    """A JPEG's marker segments could not be read."""


class PngStructureError(ArtError):
    """A PNG's chunks could not be read."""


class StripUnavailableError(ArtError):
    """The lossless strip cannot run here (no `jpegtran`)."""


class StripRefusedError(ArtError):
    """A strip changed pixels, left metadata behind, or failed."""


class ProposalError(ArtError):
    """The pending proposal is missing, unreadable, or does not match its record."""


class PictureReadBackError(ArtError):
    """A written track's pictures read back differently from what was written."""
