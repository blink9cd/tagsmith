"""Tests for `apply --cover common`: the cover most tracks share, put on every track."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from apply_case import _Base  # noqa: E402 - beside this module
from art_cli_case import CliCase  # noqa: E402 - beside this module
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    AlbumArt,
    AlbumTags,
    CropKind,
    Picture,
    Sidecar,
    TrackArt,
)

_RULES = ArtRules(min_px=16, max_px=200)
_NO_SHARED = "no shared cover: no track carries a front cover"


def _scan(
    *tracks: tuple[Picture, ...], sidecars: tuple[Sidecar, ...] = ()
) -> ta_scan.AlbumScan:
    rows = tuple(TrackArt(f"{i:02}.mp3", p) for i, p in enumerate(tracks, 1))
    art = AlbumArt(
        Path("/album"), rows, sidecars, AlbumTags("Band", "Record", None, len(rows)), ()
    )
    return ta_scan.scan_art(art, _RULES)


def _front(data: bytes) -> Picture:
    return Picture(3, "image/jpeg", "", data)


def _no_run(_argv: object, _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("jpegtran is not needed by these cases")


def _plan(scan: ta_scan.AlbumScan, options: ApplyOptions) -> ta_plan.ApplyPlan:
    return ta_plan.plan_apply(
        scan, _RULES, options, proposal=None, run=_no_run, which=lambda _n: None
    )


_COMMON = ApplyOptions(cover="common")


class CommonCoverPlanTest(unittest.TestCase):
    def test_the_value_is_common(self) -> None:
        self.assertEqual(ta_plan.COMMON, "common")

    def test_a_bare_track_gets_the_shared_cover_and_the_sidecar_is_written(
        self,
    ) -> None:
        shared = af.jpeg_bytes(40, 40, color=(7, 7, 7))
        scan = _scan((_front(shared),), (_front(shared),), ())
        plan = _plan(scan, _COMMON)
        self.assertIsNone(plan.refusal)
        self.assertEqual([w.rel_path for w in plan.writes], ["03.mp3"])
        self.assertEqual(plan.writes[0].changes, ("cover added",))
        self.assertEqual(plan.writes[0].pictures[0].data, shared)
        assert plan.sidecar is not None
        self.assertEqual((plan.sidecar.name, plan.sidecar.data), ("folder.jpg", shared))

    def test_a_differing_track_gets_the_cover_most_tracks_carry(self) -> None:
        shared = af.jpeg_bytes(40, 40, color=(7, 7, 7))
        odd = af.jpeg_bytes(40, 40, color=(200, 9, 9))
        scan = _scan((_front(odd),), (_front(shared),), (_front(shared),))
        plan = _plan(scan, _COMMON)
        self.assertEqual([w.rel_path for w in plan.writes], ["01.mp3"])
        self.assertEqual(plan.writes[0].changes, ("cover replaced",))
        self.assertEqual(plan.writes[0].pictures[0].data, shared)

    def test_a_cover_that_is_not_square_is_written_unchanged(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        plan = _plan(_scan((_front(wide),), ()), _COMMON)
        self.assertIsNone(plan.refusal)
        self.assertEqual(plan.writes[0].pictures[0].data, wide)
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, wide)

    def test_square_squares_the_shared_cover(self) -> None:
        options = ApplyOptions(cover="common", square=True)
        plan = _plan(_scan((_front(af.jpeg_bytes(100, 99)),), ()), options)
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (99, 99))

    def test_square_with_a_crop_squares_a_big_mismatch(self) -> None:
        options = ApplyOptions(cover="common", square=True, crop=CropKind.CENTER)
        plan = _plan(_scan((_front(af.jpeg_bytes(30, 20)),)), options)
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (20, 20))

    def test_a_crop_without_square_keeps_the_shape(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        options = ApplyOptions(cover="common", crop=CropKind.CENTER)
        plan = _plan(_scan((_front(wide),), ()), options)
        self.assertIsNone(plan.refusal)
        self.assertEqual(dict(plan.previews), {})
        self.assertEqual([w.pictures[0].data for w in plan.writes], [wide])
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, wide)

    def test_shrink_shrinks_the_shared_cover(self) -> None:
        options = ApplyOptions(cover="common", shrink=True)
        plan = _plan(_scan((_front(af.jpeg_bytes(300, 150)),)), options)
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (200, 100))

    def test_no_front_cover_on_any_track_is_refused(self) -> None:
        plan = _plan(_scan((), ()), _COMMON)
        self.assertEqual(plan.refusal, _NO_SHARED)
        self.assertFalse(plan.needs_change)


class CommonCoverApplyTest(_Base):
    def test_every_track_and_the_sidecar_get_it_and_undo_restores_every_byte(
        self,
    ) -> None:
        shared = af.jpeg_bytes(40, 40, color=(7, 7, 7))
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/jpeg", shared, "")])
        self._mp3("03.mp3", [])
        before = self._snapshot()
        report = self._apply(ApplyOptions(cover="common"))
        self.assertFalse(report.has_errors)
        for name in ("01.mp3", "02.mp3", "03.mp3"):
            pictures = ta_embed.read_pictures(self.album / name)
            self.assertEqual([p[3] for p in pictures], [shared], name)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), shared)
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)


class CommonCoverCliTest(CliCase):
    def test_no_front_cover_exits_2_with_the_message(self) -> None:
        af.write_mp3_with_pictures(
            self.album / "01.mp3", [], frames={"TPE2": "Band", "TALB": "Record"}
        )
        code, _out, err = self.run_art("--mode", "apply", "--cover", "common")
        self.assertEqual(code, 2)
        self.assertIn(_NO_SHARED, err)
