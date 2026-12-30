"""Tests for the --shrink rule over real encodes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_shrink  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap


class ShrinkTest(unittest.TestCase):
    def test_over_max_px_goes_to_max_px(self) -> None:
        data = af.jpeg_bytes(200, 200)
        rules = ArtRules(min_px=50, max_px=100, max_bytes=10**6)
        out = ta_shrink.shrink_cover(data, ta_image.probe(data), rules)
        assert out is not None
        self.assertEqual(ta_image.probe(out).width, 100)

    def test_over_max_bytes_steps_down_by_ninety_percent(self) -> None:
        data = af.noise_jpeg_bytes(120, 120)
        rules = ArtRules(min_px=40, max_px=1000, max_bytes=len(data) // 2)
        out = ta_shrink.shrink_cover(data, ta_image.probe(data), rules)
        assert out is not None
        info = ta_image.probe(out)
        self.assertLessEqual(len(out), rules.max_bytes)
        self.assertGreaterEqual(info.width, 40)
        self.assertLess(info.width, 120)

    def test_none_when_the_minimum_stops_it(self) -> None:
        data = af.noise_jpeg_bytes(60, 60)
        rules = ArtRules(min_px=55, max_px=1000, max_bytes=100)
        self.assertIsNone(ta_shrink.shrink_cover(data, ta_image.probe(data), rules))

    def test_within_both_limits_is_unchanged(self) -> None:
        data = af.jpeg_bytes(50, 50)
        rules = ArtRules(min_px=10, max_px=100)
        self.assertEqual(
            ta_shrink.shrink_cover(data, ta_image.probe(data), rules), data
        )

    def test_the_step_bound_ends_a_run_that_never_gets_under(self) -> None:
        data = af.jpeg_bytes(50, 50)
        rules = ArtRules(min_px=1, max_px=100, max_bytes=1)
        self.assertIsNone(ta_shrink.shrink_cover(data, ta_image.probe(data), rules))
