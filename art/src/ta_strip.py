"""Remove an image's metadata without touching a pixel.

PNG: the metadata chunks are cut out of the byte stream, every other chunk kept as is.
JPEG: `jpegtran -copy icc` rewrites the file losslessly from its coefficients, keeping
only the ICC profile. Either result is confirmed before it is used: the same pixels,
the same ICC bytes, and no metadata left; anything else is `StripRefusedError`.
A missing `jpegtran` is a different condition, `StripUnavailableError`: the caller
reports the strip as skipped rather than failed.
"""

from __future__ import annotations

import io
import subprocess
from collections.abc import Sequence
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import bounded_run  # the tree-killing runner: a bare timeout= cannot bound a capture
import ta_image
import ta_png
from PIL import Image
from ta_types import (
    ORIENTATION_TAG,
    ImageFormat,
    ImageRefusedError,
    RunTool,
    StripRefusedError,
    StripUnavailableError,
    Which,
)

#: The program's name; the caller's `which` finds it at runtime.
JPEGTRAN: Final = "jpegtran"
#: A bound on one jpegtran run; a cover of any allowed size finishes far inside it.
STRIP_TIMEOUT_S: Final = 60.0
#: Bytes a PNG chunk adds around its data: length, type, and checksum.
_CHUNK_OVERHEAD: Final = 12
#: The EXIF Orientation value of an upright picture.
_UPRIGHT: Final = 1
_INSTALL_HINT: Final = (
    "jpegtran is not installed: install libjpeg-turbo "
    "(e.g. brew install jpeg-turbo or apt install libjpeg-turbo-progs)"
)


def real_run(argv: Sequence[str], stdin: bytes, timeout: float) -> bytes:
    """Run *argv* (no shell) with *stdin*, bounded by *timeout*; return its stdout.

    A non-zero exit, a timeout, a program that cannot start, or empty output is a
    `StripRefusedError`.
    """
    try:
        done = bounded_run.run_bounded_bytes(argv, timeout=timeout, stdin_bytes=stdin)
    except (subprocess.TimeoutExpired, OSError) as error:
        raise StripRefusedError(f"{JPEGTRAN} failed: {type(error).__name__}") from None
    if done.returncode != 0:
        raise StripRefusedError(f"{JPEGTRAN} exited with status {done.returncode}")
    if not done.stdout:
        raise StripRefusedError(f"{JPEGTRAN} produced no output")
    return done.stdout


def _icc(data: bytes) -> bytes | None:
    """*data*'s ICC profile bytes, or None."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.info.get("icc_profile") or None
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise StripRefusedError(
            f"the image is unreadable: {type(error).__name__}"
        ) from None


def _confirm(source: bytes, stripped: bytes) -> bytes:
    """Return *stripped* once it matches *source* in pixels and ICC, metadata gone."""
    try:
        info = ta_image.probe(stripped)
    except ImageRefusedError as error:
        raise StripRefusedError(f"the stripped image is unreadable: {error}") from None
    if info.has_metadata:
        raise StripRefusedError("metadata is still present after the strip")
    if _icc(stripped) != _icc(source):
        raise StripRefusedError("the strip changed the color profile")
    try:
        same = ta_image.same_pixels(source, stripped)
    except ImageRefusedError as error:
        raise StripRefusedError(f"the stripped image is unreadable: {error}") from None
    if not same:
        raise StripRefusedError("the strip changed the pixels")
    return stripped


def _refuse_rotated(data: bytes) -> None:
    """Refuse *data* when its EXIF Orientation is not upright.

    The strip drops the tag but keeps the stored pixels, so a rotated scan would
    display sideways afterward; the pixel comparison cannot see that.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            orientation = image.getexif().get(ORIENTATION_TAG)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise StripRefusedError(
            f"the image is unreadable: {type(error).__name__}"
        ) from None
    if orientation not in (None, _UPRIGHT):
        raise StripRefusedError(
            f"orientation {orientation} would be lost: the picture is stored rotated"
        )


def strip_png(data: bytes) -> bytes:
    """*data* without its metadata chunks, every other byte kept, then confirmed."""
    chunks = ta_png.read_chunks(data)
    _refuse_rotated(data)
    parts = [data[: chunks[0].offset]]
    for chunk in chunks:
        if chunk.kind not in ta_png.METADATA_CHUNKS:
            end = chunk.offset + _CHUNK_OVERHEAD + chunk.length
            parts.append(data[chunk.offset : end])
    return _confirm(data, b"".join(parts))


def strip_jpeg(data: bytes, *, run: RunTool, which: Which) -> bytes:
    """*data* rewritten by `jpegtran -copy icc`, confirmed lossless."""
    _refuse_rotated(data)
    program = which(JPEGTRAN)
    if program is None:
        raise StripUnavailableError(_INSTALL_HINT)
    return _confirm(data, run([program, "-copy", "icc"], data, STRIP_TIMEOUT_S))


def strip_picture(
    data: bytes, fmt: ImageFormat, *, run: RunTool, which: Which
) -> bytes:
    """Strip *data* by its format."""
    if fmt is ImageFormat.PNG:
        return strip_png(data)
    return strip_jpeg(data, run=run, which=which)
