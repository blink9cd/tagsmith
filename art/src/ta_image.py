"""Pillow at the edges: measure an image, render a square cover, compare pixels.

`probe` reads the header first and refuses more than `MAX_DECODE_PIXELS` before any
pixel is decoded, then decodes once to prove the image is whole. Pillow's own
decompression-bomb guard stays on. Renders are JPEG at quality 95 with no chroma
subsampling, keep the ICC profile, and carry nothing else.
"""

from __future__ import annotations

import io
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ta_jpeg
import ta_png
from PIL import Image, ImageOps, UnidentifiedImageError
from ta_types import (
    ORIENTATION_TAG,
    IMAGE_LIMIT_BYTES,
    MAX_DECODE_PIXELS,
    ImageFormat,
    ImageInfo,
    ImageRefusedError,
    JpegStructureError,
    PngStructureError,
    SquarePlan,
)

#: The quality every rendered JPEG is saved at.
JPEG_QUALITY: Final = 95
#: Modes saved as they are; anything else is converted to RGB first.
_JPEG_MODES: Final = frozenset({"RGB", "L", "CMYK"})
#: Orientation values (EXIF) that swap the displayed width and height.
_SWAPPING_ORIENTATIONS: Final = frozenset({5, 6, 7, 8})
#: The background transparency is flattened onto for a JPEG.
_WHITE: Final = (255, 255, 255, 255)


def sniff_format(data: bytes) -> ImageFormat | None:
    """The format *data*'s signature names, or None."""
    if data.startswith(b"\xff\xd8\xff"):
        return ImageFormat.JPEG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ImageFormat.PNG
    return None


def _open(data: bytes) -> Image.Image:
    """Open *data* lazily (header only), refusing anything Pillow cannot identify."""
    try:
        return Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ImageRefusedError(
            f"not a readable image: {type(error).__name__}"
        ) from None


def _has_metadata(data: bytes, fmt: ImageFormat) -> bool:
    """True when the structure readers find a metadata segment or chunk."""
    try:
        if fmt is ImageFormat.JPEG:
            return ta_jpeg.has_jpeg_metadata(data)
        return ta_png.has_png_metadata(data)
    except (JpegStructureError, PngStructureError) as error:
        raise ImageRefusedError(str(error)) from None


def _displayed_size(image: Image.Image) -> tuple[int, int]:
    """*image*'s size as a viewer shows it, after any EXIF rotation."""
    width, height = image.size
    if image.getexif().get(ORIENTATION_TAG) in _SWAPPING_ORIENTATIONS:
        return height, width
    return width, height


def probe(data: bytes) -> ImageInfo:
    """Measure *data*: format, size, ICC, metadata; refuse anything unsafe or broken."""
    fmt = sniff_format(data)
    if fmt is None:
        raise ImageRefusedError("not a JPEG or PNG")
    if len(data) > IMAGE_LIMIT_BYTES:
        raise ImageRefusedError(f"over {IMAGE_LIMIT_BYTES} bytes")
    with _open(data) as image:
        width, height = image.size
        # A side under one pixel would reach plan_shrink and plan_square as a divisor.
        if width < 1 or height < 1:
            raise ImageRefusedError(f"{width} by {height} has no pixels")
        # The header alone gave the size, so this check runs before any decode.
        if width * height > MAX_DECODE_PIXELS:
            raise ImageRefusedError(
                f"{width} by {height} is over {MAX_DECODE_PIXELS} pixels"
            )
        has_icc = bool(image.info.get("icc_profile"))
        try:
            image.load()
        except (OSError, SyntaxError, ValueError) as error:
            raise ImageRefusedError(
                f"the image does not decode: {type(error).__name__}"
            ) from None
        # After the load: a PNG's EXIF chunk is read lazily; only a whole image counts.
        shown = _displayed_size(image)
    return ImageInfo(
        fmt, shown[0], shown[1], len(data), has_icc, _has_metadata(data, fmt)
    )


def _flatten(image: Image.Image) -> Image.Image:
    """*image* as a JPEG-safe mode, any transparency composited onto white."""
    if image.mode in _JPEG_MODES:
        return image
    rgba = image.convert("RGBA")
    white = Image.new("RGBA", rgba.size, _WHITE)
    return Image.alpha_composite(white, rgba).convert("RGB")


def _save(
    image: Image.Image, fmt: ImageFormat, icc: bytes | None, quality: int
) -> bytes:
    """Encode *image* as *fmt*, keeping only *icc*."""
    out = io.BytesIO()
    extra: dict[str, object] = {} if icc is None else {"icc_profile": icc}
    if fmt is ImageFormat.JPEG:
        image = _flatten(image)
        image.save(out, format="JPEG", quality=quality, subsampling=0, **extra)
    else:
        image.save(out, format="PNG", optimize=True, **extra)
    return out.getvalue()


def _upright(data: bytes) -> tuple[Image.Image, bytes | None]:
    """The decoded image turned upright by its EXIF Orientation, and its ICC profile."""
    probe(data)
    with _open(data) as image:
        icc = image.info.get("icc_profile") or None
        return ImageOps.exif_transpose(image), icc


def render_square(
    data: bytes, plan: SquarePlan, fmt: ImageFormat = ImageFormat.JPEG
) -> bytes:
    """Crop *data* to `plan.box`, resize to `plan.side` square, and encode as *fmt*."""
    image, icc = _upright(data)
    if (plan.width, plan.height) != image.size:
        # A crop box outside the image would be padded with black; never pad.
        raise ImageRefusedError(
            f"the plan is for {plan.width} by {plan.height}, the image shows "
            f"{image.size[0]} by {image.size[1]}"
        )
    square = image.crop(plan.box).resize(
        (plan.side, plan.side), Image.Resampling.LANCZOS
    )
    return _save(square, fmt, icc, JPEG_QUALITY)


def resize_to(
    data: bytes, size: tuple[int, int], fmt: ImageFormat, *, quality: int = JPEG_QUALITY
) -> bytes:
    """Resize *data* to *size* and encode as *fmt* (the shrink fix)."""
    image, icc = _upright(data)
    return _save(image.resize(size, Image.Resampling.LANCZOS), fmt, icc, quality)


def same_pixels(left: bytes, right: bytes) -> bool:
    """True when both images decode to the same mode, size, and pixel bytes.

    Raises `ImageRefusedError` when either exceeds size/pixel caps or fails to decode.
    """
    if len(left) > IMAGE_LIMIT_BYTES or len(right) > IMAGE_LIMIT_BYTES:
        raise ImageRefusedError(f"over {IMAGE_LIMIT_BYTES} bytes")
    with _open(left) as first, _open(right) as second:
        for img in (first, second):
            if img.size[0] * img.size[1] > MAX_DECODE_PIXELS:
                raise ImageRefusedError(f"over {MAX_DECODE_PIXELS} pixels")
        if (first.mode, first.size) != (second.mode, second.size):
            return False
        try:
            return first.tobytes() == second.tobytes()
        except (OSError, SyntaxError, ValueError) as error:
            raise ImageRefusedError(
                f"the image does not decode: {type(error).__name__}"
            ) from None
