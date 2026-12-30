"""Tests for `scan`'s art checks, built on in-memory `AlbumArt` values."""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_read  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_scan import ArtCheck  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import AlbumArt, AlbumTags, Picture, Sidecar, TrackArt  # noqa: E402

_RULES = ArtRules(min_px=16, max_px=64, max_bytes=100_000)
_TAGS = AlbumTags("Band", "Record", None, 2)


def _album(
    *tracks: tuple[Picture, ...],
    sidecars: tuple[Sidecar, ...] = (),
    error: str | None = None,
    unusable: tuple[str, ...] = (),
) -> AlbumArt:
    rows = tuple(TrackArt(f"{i:02}.mp3", pics) for i, pics in enumerate(tracks, 1))
    if error is not None:
        rows += (TrackArt("99.mp3", (), error),)
    return AlbumArt(
        album=Path("album"),
        tracks=rows,
        sidecars=sidecars,
        tags=_TAGS,
        unusable_sidecars=unusable,
    )


def _front(data: bytes) -> Picture:
    return Picture(3, "image/jpeg", "", data)


class ScanTest(unittest.TestCase):
    def test_a_lone_other_picture_counts_as_the_front_cover(self) -> None:
        cover = af.jpeg_bytes(80, 70, exif=True)
        other = Picture(0, "image/jpeg", "", cover)
        scan = ta_scan.scan_art(_album((other,), (other,)), _RULES)
        self.assertEqual(scan.cover, other)
        self.assertFalse(scan.needs_find)
        for check in (ArtCheck.HAS_METADATA, ArtCheck.OVER_LIMIT, ArtCheck.NOT_SQUARE):
            self.assertTrue(scan.has(check), check)
        self.assertFalse(scan.has(ArtCheck.NOT_FRONT_COVER))
        self.assertFalse(scan.has(ArtCheck.MISSING))

    def test_other_pictures_beside_others_are_no_cover(self) -> None:
        other = Picture(0, "image/jpeg", "", af.jpeg_bytes(32, 32))
        back = Picture(4, "image/jpeg", "", af.jpeg_bytes(32, 32))
        for pictures in ((other, other), (back,)):
            scan = ta_scan.scan_art(_album(pictures), _RULES)
            self.assertIsNone(scan.cover)
            self.assertTrue(scan.needs_find)
            self.assertTrue(scan.has(ArtCheck.NOT_FRONT_COVER))

    def test_a_clean_album_has_no_findings(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        art = _album(
            (_front(cover),), (_front(cover),), sidecars=(Sidecar("folder.jpg", cover),)
        )
        scan = ta_scan.scan_art(art, _RULES)
        self.assertEqual(scan.findings, ())
        self.assertFalse(scan.needs_find)

    def test_missing_art_needs_a_find(self) -> None:
        scan = ta_scan.scan_art(_album((), ()), _RULES)
        self.assertTrue(scan.has(ArtCheck.MISSING))
        self.assertTrue(scan.needs_find)
        self.assertIsNone(scan.cover)

    def test_art_missing_from_one_track_is_reported_by_name(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        scan = ta_scan.scan_art(_album((_front(cover),), ()), _RULES)
        self.assertTrue(scan.has(ArtCheck.MISSING))
        self.assertTrue(scan.has(ArtCheck.TRACKS_DIFFER))
        self.assertIn("02.mp3", scan.findings[0].detail)
        self.assertFalse(scan.needs_find)

    def test_a_back_cover_only_is_not_a_front_cover(self) -> None:
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(32, 32))
        scan = ta_scan.scan_art(_album((back,)), _RULES)
        self.assertTrue(scan.has(ArtCheck.NOT_FRONT_COVER))
        self.assertIsNone(scan.cover)

    def test_every_check_is_reported_with_detail(self) -> None:
        small = af.jpeg_bytes(12, 10, exif=True)
        back = Picture(4, "image/jpeg", "back", af.jpeg_bytes(8, 8))
        scan = ta_scan.scan_art(
            _album(
                (_front(small), back),
                (back,),
                sidecars=(Sidecar("folder.jpg", b"other"),),
                error="bad tag",
            ),
            _RULES,
        )
        found = {f.check for f in scan.findings}
        self.assertEqual(
            found,
            {
                ArtCheck.UNREADABLE,
                ArtCheck.SEVERAL_IMAGES,
                ArtCheck.NOT_FRONT_COVER,
                ArtCheck.TRACKS_DIFFER,
                ArtCheck.UNDER_MIN,
                ArtCheck.NOT_SQUARE,
                ArtCheck.HAS_METADATA,
                ArtCheck.SIDECAR_DIFFERS,
            },
        )
        detail = {f.check: f.detail for f in scan.findings}
        self.assertIn("12 by 10", detail[ArtCheck.NOT_SQUARE])
        self.assertIn("16", detail[ArtCheck.UNDER_MIN])
        self.assertTrue(scan.needs_find)

    def test_over_limit_in_pixels_or_bytes_and_a_missing_sidecar(self) -> None:
        big = af.jpeg_bytes(80, 80)
        scan = ta_scan.scan_art(_album((_front(big),)), _RULES)
        self.assertTrue(scan.has(ArtCheck.OVER_LIMIT))
        self.assertTrue(scan.has(ArtCheck.SIDECAR_MISSING))
        heavy = ta_scan.scan_art(
            _album((_front(af.jpeg_bytes(32, 32)),)),
            ArtRules(min_px=16, max_px=64, max_bytes=10),
        )
        self.assertTrue(heavy.has(ArtCheck.OVER_LIMIT))

    def test_an_unusable_sidecar_is_never_reported_missing(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        scan = ta_scan.scan_art(
            _album((_front(cover),), unusable=("folder.jpg",)), _RULES
        )
        self.assertTrue(scan.has(ArtCheck.SIDECAR_UNUSABLE))
        self.assertFalse(scan.has(ArtCheck.SIDECAR_MISSING))
        self.assertEqual(
            scan.findings[0].detail, f"folder.jpg: {ta_scan.UNUSABLE_SIDECAR_WORDS}"
        )
        self.assertIn("oversized", ta_scan.UNUSABLE_SIDECAR_WORDS)

    def test_an_unusable_sidecar_is_reported_on_a_coverless_album(self) -> None:
        for tracks in (((),), ((_front(b"not an image"),),)):
            scan = ta_scan.scan_art(_album(*tracks, unusable=("folder.jpg",)), _RULES)
            self.assertTrue(scan.has(ArtCheck.SIDECAR_UNUSABLE), tracks)

    def test_a_usable_and_an_unusable_sidecar_report_only_the_unusable(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        art = _album(
            (_front(cover),),
            sidecars=(Sidecar("folder.jpg", cover),),
            unusable=("folder.png",),
        )
        scan = ta_scan.scan_art(art, _RULES)
        self.assertEqual([f.check for f in scan.findings], [ArtCheck.SIDECAR_UNUSABLE])

    def test_an_album_of_unreadable_tracks_is_not_offered_to_find(self) -> None:
        scan = ta_scan.scan_art(_album(error="bad tag"), _RULES)
        self.assertTrue(scan.has(ArtCheck.UNREADABLE))
        self.assertFalse(scan.needs_find)

    def test_the_finding_names_only_the_differing_sidecar(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        sidecars = (Sidecar("Folder.JPG", cover), Sidecar("folder.png", b"other"))
        scan = ta_scan.scan_art(_album((_front(cover),), sidecars=sidecars), _RULES)
        detail = {f.check: f.detail for f in scan.findings}[ArtCheck.SIDECAR_DIFFERS]
        self.assertIn("folder.png", detail)
        self.assertNotIn("Folder.JPG", detail)

    def test_the_common_cover_is_the_most_shared_front_cover(self) -> None:
        a, b = af.jpeg_bytes(32, 32), af.jpeg_bytes(32, 32, color=(1, 1, 1))
        art = _album((_front(b),), (_front(a),), (_front(a),))
        self.assertEqual(ta_scan.common_cover(art), _front(a))

    def test_an_undecodable_cover_is_unreadable(self) -> None:
        scan = ta_scan.scan_art(_album((_front(b"\xff\xd8\xffjunk"),)), _RULES)
        self.assertTrue(scan.has(ArtCheck.UNREADABLE))
        self.assertIsNone(scan.info)


class ScanIsReadOnlyTest(unittest.TestCase):
    def test_reading_and_scanning_change_nothing_and_open_no_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve() / "Record"
            cover = af.jpeg_bytes(32, 32)
            af.write_mp3_with_pictures(
                album / "01.mp3", [(3, "image/jpeg", cover, "")], frames={"TALB": "R"}
            )
            (album / "folder.jpg").write_bytes(cover)

            def snapshot() -> dict[str, bytes]:
                return {
                    str(p.relative_to(album)): p.read_bytes()
                    for p in sorted(album.rglob("*"))
                    if p.is_file()
                } | {
                    str(p.relative_to(album)) + "/": b""
                    for p in sorted(album.rglob("*"))
                    if p.is_dir()
                }

            before = snapshot()
            with mock.patch.object(
                socket.socket, "connect", side_effect=AssertionError("network")
            ) as connect:
                art = ta_read.read_album(album, "folder")
                ta_scan.scan_art(art, _RULES)
            self.assertEqual(connect.call_count, 0)
            self.assertEqual(snapshot(), before)
            self.assertEqual(sorted(os.listdir(album)), ["01.mp3", "folder.jpg"])
