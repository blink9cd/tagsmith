"""Unit and property tests for the squaring and shrink arithmetic."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

settings.register_profile("tagsmith_ta_square", derandomize=True, deadline=None)
settings.load_profile("tagsmith_ta_square")

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ta_square as sq  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import CropKind  # noqa: E402 - import follows the src sys.path bootstrap

_SIDES = st.integers(min_value=1, max_value=20_000)
_RATIOS = st.floats(min_value=0.0, max_value=0.5, allow_nan=False)


class PlanSquareTest(unittest.TestCase):
    def test_square_is_left_alone(self) -> None:
        plan = sq.plan_square(1000, 1000, 0.01)
        self.assertEqual(
            (plan.kind, plan.side, plan.box), (CropKind.NONE, 1000, (0, 0, 1000, 1000))
        )
        self.assertFalse(plan.big_mismatch)

    def test_owner_example_1000_by_994_becomes_997(self) -> None:
        plan = sq.plan_square(1000, 994, 0.01)
        self.assertEqual(plan.kind, CropKind.MIDPOINT)
        self.assertEqual(plan.side, 997)
        self.assertEqual(plan.box, (1, 0, 998, 994))
        self.assertFalse(plan.big_mismatch)

    def test_portrait_small_mismatch_crops_the_height(self) -> None:
        plan = sq.plan_square(994, 1000, 0.01)
        self.assertEqual((plan.side, plan.box), (997, (0, 1, 994, 998)))

    def test_owner_example_1000_by_800_defaults_to_center_crop(self) -> None:
        plan = sq.plan_square(1000, 800, 0.01)
        self.assertTrue(plan.big_mismatch)
        self.assertEqual(
            (plan.kind, plan.side, plan.box), (CropKind.CENTER, 800, (100, 0, 900, 800))
        )

    def test_big_mismatch_split_meets_at_the_midpoint(self) -> None:
        plan = sq.plan_square(1000, 800, 0.01, CropKind.SPLIT)
        self.assertEqual(
            (plan.kind, plan.side, plan.box), (CropKind.SPLIT, 900, (50, 0, 950, 800))
        )

    def test_crop_is_ignored_for_a_small_mismatch(self) -> None:
        self.assertEqual(
            sq.plan_square(1000, 994, 0.01, CropKind.CENTER).kind, CropKind.MIDPOINT
        )

    def test_refusals(self) -> None:
        with self.assertRaises(ValueError):
            sq.plan_square(0, 10, 0.01)
        with self.assertRaises(ValueError):
            sq.plan_square(10, 8, 0.01, CropKind.MIDPOINT)

    def test_describe_names_the_crop(self) -> None:
        self.assertEqual(sq.describe(sq.plan_square(5, 5, 0.01)), "square already")
        self.assertIn("997 by 997", sq.describe(sq.plan_square(1000, 994, 0.01)))
        self.assertIn(
            "center crop to 800 by 800", sq.describe(sq.plan_square(1000, 800, 0.01))
        )

    def test_describe_names_the_split_crop(self) -> None:
        text = sq.describe(sq.plan_square(1000, 800, 0.01, CropKind.SPLIT))
        self.assertIn("split to 900 by 900", text)
        self.assertIn("big mismatch", text)


class PlanShrinkTest(unittest.TestCase):
    def test_within_the_limit_is_none(self) -> None:
        self.assertIsNone(sq.plan_shrink(3000, 3000, 3000, 1000))

    def test_square_over_the_limit_goes_to_the_limit(self) -> None:
        self.assertEqual(sq.plan_shrink(5000, 5000, 3000, 1000), (3000, 3000))

    def test_never_below_the_minimum(self) -> None:
        self.assertEqual(sq.plan_shrink(6000, 1100, 3000, 1000), (5455, 1000))

    def test_a_short_side_already_at_the_minimum_is_not_shrunk(self) -> None:
        self.assertIsNone(sq.plan_shrink(4000, 1000, 3000, 1000))


class SquarePropertyTest(unittest.TestCase):
    @given(
        width=_SIDES,
        height=_SIDES,
        ratio=_RATIOS,
        crop=st.sampled_from([None, CropKind.CENTER, CropKind.SPLIT]),
    )
    def test_fuzz_plan_square(
        self, width: int, height: int, ratio: float, crop: CropKind | None
    ) -> None:
        plan = sq.plan_square(width, height, ratio, crop)
        left, top, right, bottom = plan.box
        short, long = min(width, height), max(width, height)
        self.assertTrue(0 <= left < right <= width and 0 <= top < bottom <= height)
        self.assertTrue(short <= plan.side <= long)
        cropped_long = (right - left) if width >= height else (bottom - top)
        cropped_short = (bottom - top) if width >= height else (right - left)
        self.assertEqual(cropped_short, short)
        self.assertEqual(
            cropped_long, plan.side if plan.kind is not CropKind.CENTER else short
        )
        self.assertEqual(plan.kind is CropKind.NONE, width == height)
        self.assertEqual(
            plan.big_mismatch,
            width != height and ((long + short) // 2 - short) / short > ratio,
        )

    @given(
        width=_SIDES,
        height=_SIDES,
        max_px=st.integers(1, 20_000),
        min_px=st.integers(1, 20_000),
    )
    def test_fuzz_plan_shrink(
        self, width: int, height: int, max_px: int, min_px: int
    ) -> None:
        result = sq.plan_shrink(width, height, max_px, min_px)
        if result is None:
            return
        new_w, new_h = result
        self.assertTrue(new_w <= width and new_h <= height)
        self.assertTrue(min(new_w, new_h) >= min(min_px, min(width, height)))


if __name__ == "__main__":  # pragma: no cover - direct execution convenience
    unittest.main()
