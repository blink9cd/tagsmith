"""Tests for apply's plan: which tracks get which pictures, and the sidecar."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan_fixes  # noqa: E402 - import follows the src sys.path bootstrap
import ta_proposal  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_strip  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules, FixCategory  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    AlbumArt,
    AlbumTags,
    CropKind,
    ImageFormat,
    MatchKind,
    Picture,
    Sidecar,
    SourceName,
    TrackArt,
)

_RULES = ArtRules(min_px=16, max_px=200)
_ALL = ArtRules(min_px=16, max_px=200, fix=frozenset(FixCategory))


def _scan(
    *tracks: tuple[Picture, ...],
    sidecars: tuple[Sidecar, ...] = (),
    rules: ArtRules = _RULES,
    unusable: tuple[str, ...] = (),
    errors: tuple[str, ...] = (),
) -> ta_scan.AlbumScan:
    rows = [TrackArt(f"{i:02}.mp3", p) for i, p in enumerate(tracks, 1)]
    rows += [TrackArt(name, (), "OSError: broken") for name in errors]
    art = AlbumArt(
        Path("/album"),
        tuple(rows),
        sidecars,
        AlbumTags("Band", "Record", None, len(rows)),
        unusable,
    )
    return ta_scan.scan_art(art, rules)


def _front(data: bytes, mime: str = "image/jpeg") -> Picture:
    return Picture(3, mime, "", data)


def _no_run(_argv: object, _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("jpegtran is not needed by these cases")


def _plan(
    scan: ta_scan.AlbumScan,
    options: ApplyOptions = ApplyOptions(),
    *,
    rules: ArtRules = _RULES,
    proposal: tuple[ta_proposal.Proposal, dict[str, bytes]] | None = None,
) -> ta_plan.ApplyPlan:
    return ta_plan.plan_apply(
        scan, rules, options, proposal=proposal, run=_no_run, which=lambda _n: None
    )


def _record(
    crop: CropKind, images: dict[str, bytes]
) -> tuple[ta_proposal.Proposal, dict[str, bytes]]:
    record = ta_proposal.Proposal(
        SourceName.DEEZER,
        "Band",
        "Record",
        "https://img.example/a.jpg",
        MatchKind.EXACT,
        100,
        80,
        False,
        "2026-12-14T00:00:00+00:00",
        "0" * 64,
        crop,
        (),
    )
    return record, images


class UnchangedPictureFixesTest(unittest.TestCase):
    def test_clean_album_plans_nothing(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        plan = _plan(_scan((_front(cover),), sidecars=(Sidecar("folder.jpg", cover),)))
        self.assertFalse(plan.needs_change)

    def test_png_metadata_is_stripped_per_track_and_a_missing_sidecar_written(
        self,
    ) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        plan = _plan(_scan((_front(cover, "image/png"),)))
        self.assertEqual(len(plan.writes), 1)
        self.assertEqual(plan.writes[0].changes, ("metadata stripped",))
        written = plan.writes[0].pictures[0].data
        self.assertFalse(ta_image.probe(written).has_metadata)
        assert plan.sidecar is not None
        self.assertEqual(
            (plan.sidecar.name, plan.sidecar.data), ("folder.png", written)
        )

    def test_one_cover_on_every_track_is_stripped_once(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        both = (cover, cover, af.png_bytes(32, 33, text="scan"))
        fronts = [(_front(data, "image/png"),) for data in both]
        scan = _scan(*fronts, sidecars=(Sidecar("folder.png", cover),))
        with mock.patch.object(
            ta_strip, "strip_picture", wraps=ta_strip.strip_picture
        ) as strip:
            plan = _plan(scan)
        self.assertEqual(strip.call_count, 2)
        self.assertEqual(len(plan.writes), 3)
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, plan.writes[0].pictures[0].data)

    def test_a_strip_that_cannot_run_is_noted_for_every_track(self) -> None:
        cover = af.jpeg_bytes(32, 32, comment=b"x")
        plan = _plan(_scan((_front(cover),), (_front(cover),)))
        skipped = [n for n in plan.notes if ta_plan_fixes.STRIP_SKIPPED in n]
        self.assertEqual(len(skipped), 3)  # both tracks and the new sidecar

    def test_a_differing_sidecar_is_reported_not_written(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        plan = _plan(
            _scan((_front(cover),), sidecars=(Sidecar("Folder.jpg", b"other"),))
        )
        self.assertIsNone(plan.sidecar)
        self.assertTrue(any("Folder.jpg" in note for note in plan.notes))

    def test_remove_extra_images_keeps_the_first_front_cover(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        scan = _scan(
            (_front(cover), back), sidecars=(Sidecar("folder.jpg", cover),), rules=_ALL
        )
        plan = _plan(scan, rules=_ALL)
        self.assertEqual([p.picture_type for p in plan.writes[0].pictures], [3])
        self.assertEqual(plan.writes[0].changes, ("removed 1 extra picture(s)",))

    def test_a_front_cover_after_another_picture_is_not_called_stripped(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        scan = _scan(
            (back, _front(cover)), sidecars=(Sidecar("folder.jpg", cover),), rules=_ALL
        )
        plan = _plan(scan, rules=_ALL)
        self.assertEqual(plan.writes[0].changes, ("removed 1 extra picture(s)",))

    def test_the_default_keeps_extra_images(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        plan = _plan(
            _scan((_front(cover), back), sidecars=(Sidecar("folder.jpg", cover),))
        )
        self.assertFalse(plan.needs_change)

    def test_remove_extra_images_without_a_front_cover_keeps_everything(self) -> None:
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        plan = _plan(_scan((back,)), rules=_ALL)
        self.assertEqual(plan.writes, ())

    def test_unreadable_and_pictureless_tracks_are_left_alone(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        scan = _scan(
            (_front(cover),),
            (),
            sidecars=(Sidecar("folder.jpg", cover),),
            errors=("bad.mp3",),
        )
        self.assertFalse(_plan(scan).needs_change)

    def test_the_fix_categories_off_change_nothing(self) -> None:
        off = ArtRules(min_px=16, max_px=200, fix=frozenset())
        scan = _scan((_front(af.png_bytes(32, 32, text="x"), "image/png"),), rules=off)
        self.assertFalse(_plan(scan, rules=off).needs_change)

    def test_a_sidecar_alone_is_written_unstripped_when_strip_is_off(self) -> None:
        only = ArtRules(
            min_px=16, max_px=200, fix=frozenset({FixCategory.WRITE_SIDECAR})
        )
        cover = af.png_bytes(32, 32, text="scan")
        plan = _plan(_scan((_front(cover, "image/png"),), rules=only), rules=only)
        self.assertEqual(plan.writes, ())
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, cover)

    def test_the_sidecar_is_not_written_without_a_cover(self) -> None:
        self.assertIsNone(_plan(_scan(())).sidecar)


class StripSkippedTest(unittest.TestCase):
    """P3: a strip that cannot run is a per-picture note, and the apply carries on."""

    def test_missing_jpegtran_skips_the_strip_and_names_it(self) -> None:
        dirty = af.jpeg_bytes(32, 32, comment=b"scan")
        plan = _plan(_scan((_front(dirty),)))
        self.assertEqual(plan.writes, ())
        self.assertTrue(any("01.mp3" in n and "jpegtran" in n for n in plan.notes))
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, dirty)
        self.assertEqual(len(plan.notes), len(set(plan.notes)))

    def test_a_working_jpegtran_strips_the_jpeg(self) -> None:
        clean = af.jpeg_bytes(32, 32)
        dirty = af.jpeg_bytes(32, 32, comment=b"scan")
        scan = _scan((_front(dirty),), sidecars=(Sidecar("folder.jpg", clean),))
        plan = ta_plan.plan_apply(
            scan,
            _RULES,
            ApplyOptions(),
            proposal=None,
            run=lambda _a, _s, _t: clean,
            which=lambda _n: "/x/jpegtran",
        )
        self.assertEqual(plan.writes[0].pictures[0].data, clean)

    def test_a_rotated_jpeg_is_skipped_for_its_orientation(self) -> None:
        rotated = af.jpeg_bytes(32, 32, comment=b"x", orientation=6)
        plan = _plan(_scan((_front(rotated),)))
        self.assertEqual(plan.writes, ())
        self.assertTrue(any("orientation" in n for n in plan.notes))

    def test_an_unreadable_picture_is_skipped_and_the_other_tracks_proceed(
        self,
    ) -> None:
        good = af.png_bytes(32, 32, text="x")
        scan = _scan((_front(b"junk"),), (_front(good, "image/png"),))
        plan = _plan(scan)
        self.assertEqual([w.rel_path for w in plan.writes], ["02.mp3"])
        self.assertTrue(
            any("01.mp3" in n and "not a JPEG or PNG" in n for n in plan.notes)
        )

    def test_a_named_cover_that_cannot_be_stripped_is_kept_with_a_note(self) -> None:
        dirty = af.jpeg_bytes(32, 32, comment=b"x")
        plan = _plan(
            _scan((_front(af.jpeg_bytes(20, 20)),)),
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": dirty}),
        )
        self.assertEqual(plan.writes[0].pictures[0].data, dirty)
        self.assertTrue(any("strip skipped" in n for n in plan.notes))


class NamedCoverTest(unittest.TestCase):
    def test_candidate_goes_on_every_track_with_its_sidecar(self) -> None:
        new = af.jpeg_bytes(40, 40, color=(5, 5, 5))
        proposal = _record(CropKind.NONE, {"proposal.jpg": new})
        scan = _scan((_front(af.jpeg_bytes(20, 20)),), ())
        plan = _plan(scan, ApplyOptions(cover=ta_plan.CANDIDATE), proposal=proposal)
        self.assertEqual([w.pictures[0].data for w in plan.writes], [new, new])
        self.assertEqual(
            [w.changes for w in plan.writes], [("cover replaced",), ("cover added",)]
        )
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.data, new)

    def test_candidate_big_mismatch_takes_center_unless_split(self) -> None:
        center, split = af.jpeg_bytes(40, 40), af.jpeg_bytes(40, 40, color=(1, 1, 1))
        images = {"proposal-center.jpg": center, "proposal-split.jpg": split}
        scan = _scan(())
        default = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.CENTER, images),
        )
        self.assertEqual(default.writes[0].pictures[0].data, center)
        chosen = _plan(
            scan,
            ApplyOptions(cover="candidate", crop=CropKind.SPLIT),
            proposal=_record(CropKind.CENTER, images),
        )
        self.assertEqual(chosen.writes[0].pictures[0].data, split)

    def test_a_crop_image_missing_from_the_proposal_is_refused(self) -> None:
        proposal = _record(
            CropKind.CENTER, {"proposal-center.jpg": af.jpeg_bytes(40, 40)}
        )
        plan = _plan(
            _scan(()),
            ApplyOptions(cover="candidate", crop=CropKind.SPLIT),
            proposal=proposal,
        )
        self.assertIn("proposal-split", plan.refusal or "")

    def test_refusals(self) -> None:
        scan = _scan((_front(af.jpeg_bytes(30, 20)),))
        self.assertIn(
            "find", _plan(scan, ApplyOptions(cover="candidate")).refusal or ""
        )
        self.assertIn(
            "--square", _plan(scan, ApplyOptions(cover="track:01.mp3")).refusal or ""
        )
        self.assertIn(
            "no track", _plan(scan, ApplyOptions(cover="track:09.mp3")).refusal or ""
        )
        self.assertIn(
            "no cover", _plan(_scan(()), ApplyOptions(shrink=True)).refusal or ""
        )

    def test_a_big_mismatch_with_square_writes_previews_and_refuses(self) -> None:
        scan = _scan((_front(af.png_bytes(30, 20)),))
        plan = _plan(scan, ApplyOptions(square=True))
        self.assertIn("--crop", plan.refusal or "")
        self.assertEqual(
            sorted(plan.previews), ["proposal-center.png", "proposal-split.png"]
        )
        self.assertFalse(plan.needs_change)

    def test_a_big_mismatch_with_a_crop_renders_it(self) -> None:
        scan = _scan((_front(af.png_bytes(30, 20), "image/png"),))
        plan = _plan(scan, ApplyOptions(square=True, crop=CropKind.CENTER))
        self.assertEqual(ta_image.probe(plan.writes[0].pictures[0].data).width, 20)

    def test_square_small_mismatch_keeps_the_owners_png(self) -> None:
        scan = _scan((_front(af.png_bytes(100, 99), "image/png"),))
        plan = _plan(scan, ApplyOptions(square=True))
        picture = plan.writes[0].pictures[0]
        self.assertEqual(
            (picture.mime, ta_image.probe(picture.data).width), ("image/png", 99)
        )
        self.assertIs(ta_image.probe(picture.data).format, ImageFormat.PNG)

    def test_square_on_a_square_cover_changes_nothing(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        scan = _scan((_front(cover),), sidecars=(Sidecar("folder.jpg", cover),))
        self.assertFalse(_plan(scan, ApplyOptions(square=True)).needs_change)

    def test_an_oversized_candidate_is_kept_without_shrink(self) -> None:
        big = af.jpeg_bytes(300, 300)
        proposal = _record(CropKind.NONE, {"proposal.jpg": big})
        plan = _plan(_scan(()), ApplyOptions(cover="candidate"), proposal=proposal)
        self.assertEqual(plan.writes[0].pictures[0].data, big)
        self.assertTrue(any("--shrink" in note for note in plan.notes))

    def test_a_named_cover_removes_every_other_picture(self) -> None:
        old = af.jpeg_bytes(20, 20)
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        new = af.jpeg_bytes(40, 40, color=(5, 5, 5))
        scan = _scan((_front(old), back), rules=_RULES)
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertEqual(
            [(p.picture_type, p.data) for p in plan.writes[0].pictures], [(3, new)]
        )

    def test_a_track_already_holding_the_new_cover_is_not_written(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan(
            (_front(new),),
            (_front(af.jpeg_bytes(20, 20)),),
            sidecars=(Sidecar("folder.jpg", new),),
        )
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertEqual([w.rel_path for w in plan.writes], ["02.mp3"])
        self.assertIsNone(plan.sidecar)

    def test_an_unreadable_track_is_noted_and_skipped(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan((_front(af.jpeg_bytes(20, 20)),), errors=("bad.mp3",))
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertEqual([w.rel_path for w in plan.writes], ["01.mp3"])
        self.assertTrue(any("bad.mp3" in n for n in plan.notes))

    def test_a_track_cover_is_applied_to_the_others(self) -> None:
        keep = af.jpeg_bytes(40, 40, color=(9, 9, 9))
        scan = _scan((_front(af.jpeg_bytes(20, 20)),), (_front(keep),))
        plan = _plan(scan, ApplyOptions(cover="track:02.mp3"))
        self.assertEqual([w.rel_path for w in plan.writes], ["01.mp3"])
        self.assertEqual(plan.writes[0].pictures[0].data, keep)


class FileCoverTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_a_cover_file_keeps_the_owners_format(self) -> None:
        image = self.root / "art.png"
        image.write_bytes(af.png_bytes(40, 40))
        scan = _scan((_front(af.jpeg_bytes(20, 20)),))
        plan = _plan(scan, ApplyOptions(cover=str(image)))
        self.assertEqual(plan.writes[0].pictures[0].mime, "image/png")
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.name, "folder.png")

    def test_a_cover_file_that_cannot_be_read_names_the_file(self) -> None:
        missing = self.root / "gone.png"
        plan = _plan(
            _scan((_front(af.jpeg_bytes(20, 20)),)), ApplyOptions(cover=str(missing))
        )
        self.assertIn("gone.png", plan.refusal or "")

    def test_a_cover_file_that_is_not_an_image_is_refused(self) -> None:
        text = self.root / "note.png"
        text.write_bytes(b"not an image")
        plan = _plan(_scan(()), ApplyOptions(cover=str(text)))
        self.assertIn("not a JPEG or PNG", plan.refusal or "")


class ShrinkOptionTest(unittest.TestCase):
    def test_shrink_reworks_the_common_cover_and_keeps_its_shape(self) -> None:
        big = af.jpeg_bytes(300, 150)
        plan = _plan(_scan((_front(big),)), ApplyOptions(shrink=True))
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (200, 100))

    def test_shrink_the_minimum_stops_is_refused(self) -> None:
        data = af.noise_jpeg_bytes(60, 60)
        rules = ArtRules(min_px=55, max_px=1000, max_bytes=100)
        plan = _plan(
            _scan((_front(data),), rules=rules), ApplyOptions(shrink=True), rules=rules
        )
        self.assertIn("minimum", plan.refusal or "")

    def test_a_cover_within_the_limits_needs_no_shrink(self) -> None:
        cover = af.jpeg_bytes(50, 50)
        scan = _scan((_front(cover),), sidecars=(Sidecar("folder.jpg", cover),))
        self.assertFalse(_plan(scan, ApplyOptions(shrink=True)).needs_change)


class SidecarTest(unittest.TestCase):
    def test_a_named_cover_replaces_every_other_sidecar(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan(
            (_front(new),), sidecars=(Sidecar("folder.png", af.png_bytes(8, 8)),)
        )
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        assert plan.sidecar is not None
        self.assertEqual(plan.sidecar.name, "folder.jpg")

    def test_a_sidecar_that_differs_only_in_letter_case_is_not_rewritten(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan((_front(new),), sidecars=(Sidecar("Folder.jpg", new),))
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertIsNone(plan.sidecar)

    def test_a_link_on_the_target_name_refuses_a_named_cover(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan((_front(af.jpeg_bytes(20, 20)),), unusable=("Folder.JPG",))
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertIn("Folder.JPG", plan.refusal or "")
        self.assertFalse(plan.needs_change)

    def test_another_unusable_sidecar_is_left_alone_with_a_note(self) -> None:
        new = af.jpeg_bytes(40, 40)
        scan = _scan((_front(af.jpeg_bytes(20, 20)),), unusable=("folder.png",))
        plan = _plan(
            scan,
            ApplyOptions(cover="candidate"),
            proposal=_record(CropKind.NONE, {"proposal.jpg": new}),
        )
        self.assertIsNone(plan.refusal)
        self.assertTrue(any("folder.png" in n for n in plan.notes))

    def test_an_unusable_sidecar_stops_the_missing_sidecar_write(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        plan = _plan(_scan((_front(cover),), unusable=("folder.jpg",)))
        self.assertIsNone(plan.sidecar)
        self.assertTrue(any("folder.jpg" in n for n in plan.notes))
