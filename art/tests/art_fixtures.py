"""Image and MP3 builders for the art tests: every picture is made here, in memory.

Pillow draws each image, so a test controls its size, format, and every metadata block
it carries; `write_mp3_with_pictures` wraps one silent MPEG frame in an ID3v2 tag
holding the given APIC frames. Importers put `src/` on `sys.path` first.
"""

from __future__ import annotations

import io
import os
import random
import re
import socket
import struct
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from mutagen.id3 import APIC, ID3, Frames
from PIL import Image, ImageCms, PngImagePlugin
from ta_types import SourceUnavailableError

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes), as the album tests use.
AUDIO_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: An EXIF tag (0x010F, the camera make) every EXIF fixture sets.
_EXIF_MAKE: Final = 0x010F
_EXIF_ORIENTATION: Final = 0x0112
#: The TIFF field type of ASCII text.
_ASCII_TYPE: Final = 2
#: Seconds a live test waits for a host's port 443 before skipping as unreachable.
_REACH_TIMEOUT_S: Final = 5.0
#: A minimal XMP packet.
_XMP: Final = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/></x:xmpmeta>'


def srgb_profile() -> bytes:
    """Return an sRGB ICC profile's bytes."""
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _canvas(width: int, height: int, color: tuple[int, int, int]) -> Image.Image:
    """A solid image with a contrasting top-left quarter, so crops are visible."""
    image = Image.new("RGB", (width, height), color)
    image.paste((20, 20, 220), (0, 0, max(1, width // 4), max(1, height // 4)))
    return image


def _text_orientation_exif(value: str) -> bytes:
    """EXIF bytes whose Orientation is malformed: ASCII text of up to three characters.

    Pillow writes Orientation only as a number, so the one-entry IFD is packed by hand.
    """
    text = value.encode("ascii") + b"\0"
    entry = struct.pack(">HHI4s", _EXIF_ORIENTATION, _ASCII_TYPE, len(text), text)
    return b"Exif\0\0MM\0*" + struct.pack(">IH", 8, 1) + entry + struct.pack(">I", 0)


def jpeg_bytes(
    width: int,
    height: int,
    *,
    exif: bool = False,
    comment: bytes | None = None,
    xmp: bool = False,
    icc: bool = False,
    color: tuple[int, int, int] = (200, 40, 40),
    orientation: int | str | None = None,
) -> bytes:
    """Return a JPEG of *width* by *height* carrying the chosen metadata blocks."""
    image = _canvas(width, height, color)
    params: dict[str, object] = {"quality": 90}
    if isinstance(orientation, str):
        params["exif"] = _text_orientation_exif(orientation)
    elif exif or orientation is not None:
        data = Image.Exif()
        if exif:
            data[_EXIF_MAKE] = "Example Camera"
        if orientation is not None:
            data[_EXIF_ORIENTATION] = orientation
        params["exif"] = data.tobytes()
    if comment is not None:
        params["comment"] = comment
    if xmp:
        params["xmp"] = _XMP
    if icc:
        params["icc_profile"] = srgb_profile()
    out = io.BytesIO()
    image.save(out, "JPEG", **params)
    return out.getvalue()


def noise_jpeg_bytes(width: int, height: int, seed: int = 0) -> bytes:
    """Return a JPEG of random pixels: large, and its size falls with its side."""
    rng = random.Random(seed)
    image = Image.new("RGB", (width, height))
    image.putdata(
        [
            (rng.randrange(256), rng.randrange(256), rng.randrange(256))
            for _pixel in range(width * height)
        ]
    )
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


def png_bytes(
    width: int,
    height: int,
    *,
    text: str | None = None,
    icc: bool = False,
    orientation: int | None = None,
) -> bytes:
    """Return a PNG of *width* by *height*, with a `tEXt` comment when *text* is set.

    *orientation* adds an `eXIf` chunk carrying that EXIF Orientation.
    """
    image = _canvas(width, height, (40, 160, 40))
    params: dict[str, object] = {}
    if orientation is not None:
        exif = Image.Exif()
        exif[_EXIF_ORIENTATION] = orientation
        params["exif"] = exif.tobytes()
    if text is not None:
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", text)
        params["pnginfo"] = info
    if icc:
        params["icc_profile"] = srgb_profile()
    out = io.BytesIO()
    image.save(out, "PNG", **params)
    return out.getvalue()


def write_mp3_with_pictures(
    path: Path,
    pictures: Sequence[tuple[int, str, bytes, str]],
    *,
    frames: Mapping[str, str] | None = None,
    v2_version: int = 4,
) -> Path:
    """Write a silent MP3 at *path* with (type, mime, data, description) APIC frames."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO_FRAME)
    id3 = ID3()
    for frame_id, value in (frames or {}).items():
        id3.add(Frames[frame_id](encoding=3, text=[value]))
    for picture_type, mime, data, description in pictures:
        id3.add(
            APIC(encoding=3, mime=mime, type=picture_type, desc=description, data=data)
        )
    id3.save(path, v2_version=v2_version, v23_sep=None)
    return path


class FakeFetch:
    """A `Fetch` answering from a URL-prefix table and recording every call.

    The longest matching prefix wins; a reply that is an exception is raised. A URL no
    prefix matches raises `OSError`, the way an unreachable host does.
    """

    def __init__(self, replies: Mapping[str, bytes | BaseException]) -> None:
        """Answer from *replies*."""
        self.replies = dict(replies)
        self.calls: list[tuple[str, dict[str, str], int]] = []

    def __call__(
        self, url: str, *, timeout: float, limit: int, headers: Mapping[str, str]
    ) -> bytes:
        """Record the call and answer it."""
        self.calls.append((url, dict(headers), limit))
        for prefix in sorted(self.replies, key=len, reverse=True):
            if url.startswith(prefix):
                reply = self.replies[prefix]
                if isinstance(reply, BaseException):
                    raise reply
                return reply
        raise OSError(f"no fake reply for {url}")


def skip_unless_reachable(case: unittest.TestCase, host: str) -> None:
    """Skip *case* when offline or *host* cannot be reached on port 443."""
    if os.environ.get("TAGSMITH_OFFLINE") == "1":
        case.skipTest("TAGSMITH_OFFLINE=1")
    try:
        socket.create_connection((host, 443), timeout=_REACH_TIMEOUT_S).close()
    except OSError:
        case.skipTest(f"{host} is unreachable")


def throttle_skip_reason(error: SourceUnavailableError, service: str) -> str | None:
    """Return the skip reason when *error* is *service*'s throttle reply, else None.

    Only an HTTP 503 or 429 counts (ruling T5-6); a malformed reply or any other
    failure must fail the live test.
    """
    match = re.search(r"HTTP (503|429)$", str(error))
    return f"{service} throttled the request (HTTP {match.group(1)})" if match else None
