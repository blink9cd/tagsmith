"""`--shrink`: bring a cover within `max_px` and `max_bytes`, never under `min_px`.

Over `max_px`, the long side goes to `max_px`. Still over `max_bytes`, the side steps
down by 10% at a time, each attempt encoded from the original so the image is encoded
once; a step that would go under `min_px` ends the attempt with None.
"""

from __future__ import annotations

from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ta_image
import ta_square
from ta_rules import ArtRules
from ta_types import ImageInfo

SHRINK_STEP: Final = 0.9
#: A bound on the steps: 0.9 ** 40 is under 2%, far below any sane minimum.
MAX_STEPS: Final = 40


def shrink_cover(data: bytes, info: ImageInfo, rules: ArtRules) -> bytes | None:
    """*data* within the limits, *data* itself when already within, None when impossible."""
    size = ta_square.plan_shrink(info.width, info.height, rules.max_px, rules.min_px)
    width, height = size or (info.width, info.height)
    out = (
        data if size is None else ta_image.resize_to(data, (width, height), info.format)
    )
    for _step in range(MAX_STEPS):
        if len(out) <= rules.max_bytes:
            return out
        width, height = round(width * SHRINK_STEP), round(height * SHRINK_STEP)
        if min(width, height) < rules.min_px:
            return None
        out = ta_image.resize_to(data, (width, height), info.format)
    return None
