"""Tests for reading an album's pictures, sidecars, and query tags."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_read  # noqa: E402 - import follows the src sys.path bootstrap
from ak_errors import AlbumUnusableError  # noqa: E402 - on sys.path through ta_located
from ta_types import IMAGE_LIMIT_BYTES  # noqa: E402 - import follows the src sys.path bootstrap

_TAGS = {
    "TPE2": "Example Band",
    "TPE1": "Example Singer",
    "TALB": "First Record",
    "TDRC": "2001-05-01",
}


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class ReadAlbumTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name).resolve() / "First Record"
        self.album.mkdir()

    def test_pictures_tags_and_sidecars(self) -> None:
        cover = af.jpeg_bytes(20, 20)
        af.write_mp3_with_pictures(
            self.album / "01.mp3", [(3, "image/jpeg", cover, "")], frames=_TAGS
        )
        af.write_mp3_with_pictures(self.album / "02.mp3", [], frames=_TAGS)
        (self.album / "Folder.JPG").write_bytes(cover)
        (self.album / "cover.jpg").write_bytes(cover)
        (self.album / ".tagsmith").mkdir()
        art = ta_read.read_album(self.album, "folder")
        self.assertEqual([t.rel_path for t in art.tracks], ["01.mp3", "02.mp3"])
        self.assertEqual(art.tracks[0].pictures[0].data, cover)
        self.assertEqual(art.tracks[1].pictures, ())
        self.assertEqual([s.name for s in art.sidecars], ["Folder.JPG"])
        self.assertEqual(
            (
                art.tags.album_artist,
                art.tags.album,
                art.tags.year,
                art.tags.track_count,
            ),
            ("Example Band", "First Record", 2001, 2),
        )

    def test_artist_falls_back_to_tpe1_and_a_bad_year_is_none(self) -> None:
        frames = {"TPE1": "Example Singer", "TALB": "First Record", "TDRC": "unknown"}
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames=frames)
        tags = ta_read.read_album(self.album, "folder").tags
        self.assertEqual((tags.album_artist, tags.year), ("Example Singer", None))

    def test_an_unreadable_track_is_recorded_not_fatal(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames=_TAGS)
        (self.album / "02.mp3").write_bytes(b"ID3\x04\x00\x00\xff\xff\xff\xff")
        art = ta_read.read_album(self.album, "folder")
        self.assertIsNotNone(art.tracks[1].error)
        self.assertEqual(art.tracks[1].pictures, ())
        self.assertEqual(art.tags.album, "First Record")

    def test_no_track_with_names_gives_empty_tags(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [])
        tags = ta_read.read_album(self.album, "folder").tags
        self.assertEqual((tags.album_artist, tags.album), ("", ""))

    def test_a_track_with_no_tag_has_no_pictures_and_no_error(self) -> None:
        (self.album / "01.mp3").write_bytes(af.AUDIO_FRAME)
        track = ta_read.read_album(self.album, "folder").tracks[0]
        self.assertEqual((track.pictures, track.error), ((), None))

    def _one_track(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames=_TAGS)

    def test_a_linked_sidecar_is_unusable_not_absent(self) -> None:
        self._one_track()
        (self.album / "real.jpg").write_bytes(b"x")
        _symlink_or_skip(self, self.album / "folder.jpg", self.album / "real.jpg")
        art = ta_read.read_album(self.album, "folder")
        self.assertEqual((art.sidecars, art.unusable_sidecars), ((), ("folder.jpg",)))

    def test_an_unreadable_sidecar_is_unusable(self) -> None:
        self._one_track()
        (self.album / "folder.png").write_bytes(b"x")
        with mock.patch.object(
            ta_read.ak_files, "read_regular", side_effect=PermissionError
        ):
            art = ta_read.read_album(self.album, "folder")
        self.assertEqual(art.unusable_sidecars, ("folder.png",))

    def test_an_oversized_sidecar_is_unusable(self) -> None:
        self._one_track()
        with (self.album / "Folder.jpg").open("wb") as handle:
            handle.truncate(IMAGE_LIMIT_BYTES + 1)
        art = ta_read.read_album(self.album, "folder")
        self.assertEqual((art.sidecars, art.unusable_sidecars), ((), ("Folder.jpg",)))

    def test_a_garbled_tag_is_recorded_per_track(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames=_TAGS)
        af.write_mp3_with_pictures(self.album / "02.mp3", [], frames=_TAGS)
        (self.album / "01.mp3").write_bytes(
            b"ID3\x04\x00\x00\x00\x00\x00\x7f" + b"\xff" * 8
        )
        art = ta_read.read_album(self.album, "folder")
        self.assertIsNotNone(art.tracks[0].error)
        self.assertIsNone(art.tracks[1].error)

    def test_any_parser_failure_is_recorded_per_track(self) -> None:
        self._one_track()
        for error in (struct.error("x"), IndexError("x"), KeyError("x")):
            with mock.patch.object(
                ta_read.ta_embed, "read_pictures", side_effect=error
            ):
                track = ta_read.read_album(self.album, "folder").tracks[0]
            self.assertIn(type(error).__name__, track.error or "")

    def test_type_and_attribute_errors_at_the_mutagen_seam_are_per_track(
        self,
    ) -> None:
        self._one_track()
        for error in (TypeError("x"), AttributeError("x")):
            for seam in ("read_pictures", "ID3"):
                owner = ta_read.ta_embed if seam == "read_pictures" else ta_read
                with mock.patch.object(owner, seam, side_effect=error):
                    track = ta_read.read_album(self.album, "folder").tracks[0]
                self.assertIn(type(error).__name__, track.error or "", seam)

    def test_a_malformed_text_frame_reads_as_empty_and_keeps_the_pictures(
        self,
    ) -> None:
        cover = (3, "image/png", af.png_bytes(8, 8), "")
        af.write_mp3_with_pictures(self.album / "01.mp3", [cover], frames=_TAGS)

        class _Frame:
            text = 5

        class _Tag:
            def getall(self, name: str) -> list[object]:
                return [_Frame()] if name == "TALB" else [object()]

        with mock.patch.object(ta_read, "ID3", return_value=_Tag()):
            art = ta_read.read_album(self.album, "folder")
        self.assertIsNone(art.tracks[0].error)
        self.assertTrue(art.tracks[0].pictures)
        self.assertEqual(art.tags.album, "")

    def test_an_album_with_no_tracks_is_refused(self) -> None:
        with self.assertRaises(AlbumUnusableError):
            ta_read.read_album(self.album, "folder")

    def test_sidecar_names(self) -> None:
        self.assertEqual(
            ta_read.sidecar_names("Folder"), {"folder.jpg", "folder.jpeg", "folder.png"}
        )
