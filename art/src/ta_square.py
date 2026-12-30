"""The owner's squaring rule and the shrink limit, as pure arithmetic.

Never pad. A small mismatch is split down the middle: the long side is center-cropped
and the short side stretched, both to the midpoint (1000 by 994 becomes 997 by 997).
Past *ask_ratio* (the short side stretched by more than that fraction) the mismatch is
big: the default is a center crop to the short side (1000 by 800 becomes 800 by 800),
and the split to the midpoint is the alternative.
"""

from __future__ import annotations

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import CropKind, SquarePlan

_CHOSEN_CROPS = frozenset({CropKind.CENTER, CropKind.SPLIT})


# fuzz-target
def plan_square(
    width: int, height: int, ask_ratio: float, crop: CropKind | None = None
) -> SquarePlan:
    """Return how *width* by *height* becomes square; *crop* picks for a big mismatch."""
    if width < 1 or height < 1:
        raise ValueError("an image has at least one pixel on each side")
    if crop is not None and crop not in _CHOSEN_CROPS:
        raise ValueError(f"a big mismatch is cropped center or split, not {crop}")
    if width == height:
        return SquarePlan(
            width, height, width, (0, 0, width, height), CropKind.NONE, False
        )
    long_side, short_side = max(width, height), min(width, height)
    midpoint = (long_side + short_side) // 2
    big = (midpoint - short_side) / short_side > ask_ratio
    kind = (crop or CropKind.CENTER) if big else CropKind.MIDPOINT
    side = short_side if kind is CropKind.CENTER else midpoint
    offset = (long_side - side) // 2
    if width > height:
        box = (offset, 0, offset + side, height)
    else:
        box = (0, offset, width, offset + side)
    return SquarePlan(width, height, side, box, kind, big)


# fuzz-target
def plan_shrink(
    width: int, height: int, max_px: int, min_px: int
) -> tuple[int, int] | None:
    """The size a cover over *max_px* shrinks to, never below *min_px*; None to keep it."""
    if width < 1 or height < 1:
        raise ValueError("an image has at least one pixel on each side")
    long_side, short_side = max(width, height), min(width, height)
    if long_side <= max_px:
        return None
    scale = max(max_px / long_side, min_px / short_side)
    if scale >= 1:
        return None
    return max(1, round(width * scale)), max(1, round(height * scale))


def describe(plan: SquarePlan) -> str:
    """Say in words what `plan` does, as `scan` reports it."""
    if plan.kind is CropKind.NONE:
        return "square already"
    size = f"{plan.width} by {plan.height}"
    if plan.kind is CropKind.MIDPOINT:
        return f"{size}: split to {plan.side} by {plan.side}"
    side = plan.side
    if plan.kind is CropKind.CENTER:
        return f"{size}: big mismatch; center crop to {side} by {side} (default)"
    return f"{size}: big mismatch; split to {side} by {side}"
