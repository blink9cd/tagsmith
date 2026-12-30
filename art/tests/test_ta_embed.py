"""Tests for writing one track's APIC frames with backup-compatible safety checks."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ts_tag_slice  # noqa: E402 - on sys.path through ta_located
from mutagen.id3 import ID3  # noqa: E402 - third-party import after the bootstrap
from ta_types import PictureReadBackError  # noqa: E402
from ts_errors import AudioChangedError  # noqa: E402
from ts_records import OutcomeStatus, TrackBefore  # noqa: E402


def _before(path: Path) -> TrackBefore:
    sliced = ts_tag_slice.slice_mp3(path)
    return TrackBefore(
        file_sha256_before=sliced.file_sha256,
        audio_sha256=sliced.audio_sha256,
        head_len=sliced.head_end,
        tail_len=sliced.file_size - sliced.tail_start,
    )


class EmbedTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name).resolve()

    def test_replaces_every_picture_with_the_planned_ones_and_keeps_text(self) -> None:
        old = af.jpeg_bytes(20, 20)
        back = af.jpeg_bytes(10, 10, color=(1, 2, 3))
        track = af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/jpeg", old, ""), (4, "image/jpeg", back, "back")],
            frames={"TIT2": "One"},
        )
        new = af.jpeg_bytes(30, 30, color=(9, 9, 9))
        write = ta_embed.TrackArtWrite(
            rel_path="01.mp3",
            pictures=(ta_embed.NewPicture(mime="image/jpeg", data=new),),
            changes=("cover replaced",),
        )
        outcome = ta_embed.embed_track(track, write, _before(track))
        self.assertIs(outcome.status, OutcomeStatus.CHANGED)
        self.assertEqual(outcome.consistency_changes, ("cover replaced",))
        self.assertEqual(ta_embed.read_pictures(track), ((3, "image/jpeg", "", new),))
        self.assertEqual(str(ID3(track).getall("TIT2")[0]), "One")
        self.assertEqual(
            ts_tag_slice.slice_mp3(track).audio_sha256, _before(track).audio_sha256
        )

    def test_keeps_an_id3v23_tag_at_v23(self) -> None:
        track = af.write_mp3_with_pictures(
            self.album / "02.mp3",
            [(3, "image/jpeg", af.jpeg_bytes(8, 8), "")],
            v2_version=3,
        )
        write = ta_embed.TrackArtWrite(
            "02.mp3", (ta_embed.NewPicture("image/png", af.png_bytes(8, 8)),), ()
        )
        ta_embed.embed_track(track, write, _before(track))
        self.assertEqual(ID3(track).version[:2], (2, 3))

    def test_a_track_with_no_tag_gets_one(self) -> None:
        track = self.album / "03.mp3"
        track.write_bytes(af.AUDIO_FRAME)
        write = ta_embed.TrackArtWrite(
            "03.mp3", (ta_embed.NewPicture("image/jpeg", b"\xff\xd8x"),), ()
        )
        ta_embed.embed_track(track, write, _before(track))
        self.assertEqual(len(ta_embed.read_pictures(track)), 1)

    def test_duplicate_descriptions_are_refused_before_writing(self) -> None:
        track = af.write_mp3_with_pictures(self.album / "04.mp3", [])
        twice = (
            ta_embed.NewPicture("image/jpeg", b"a"),
            ta_embed.NewPicture("image/jpeg", b"b"),
        )
        with self.assertRaises(ValueError):
            ta_embed.embed_track(
                track, ta_embed.TrackArtWrite("04.mp3", twice, ()), _before(track)
            )

    def test_changed_audio_leaves_the_original_and_no_temp(self) -> None:
        track = af.write_mp3_with_pictures(self.album / "05.mp3", [])
        before = _before(track)
        wrong = TrackBefore(
            before.file_sha256_before, "0" * 64, before.head_len, before.tail_len
        )
        original = track.read_bytes()
        with self.assertRaises(AudioChangedError):
            ta_embed.embed_track(track, ta_embed.TrackArtWrite("05.mp3", (), ()), wrong)
        self.assertEqual(track.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in self.album.iterdir()), ["05.mp3"])

    def test_a_read_back_mismatch_before_the_replace_leaves_the_original(self) -> None:
        track = af.write_mp3_with_pictures(self.album / "06.mp3", [])
        original = track.read_bytes()
        write = ta_embed.TrackArtWrite(
            "06.mp3", (ta_embed.NewPicture("image/jpeg", b"x"),), ()
        )
        with mock.patch.object(ta_embed, "read_pictures", return_value=()):
            with self.assertRaises(PictureReadBackError):
                ta_embed.embed_track(track, write, _before(track))
        self.assertEqual(track.read_bytes(), original)

    def test_a_read_back_mismatch_after_the_replace_raises(self) -> None:
        track = af.write_mp3_with_pictures(self.album / "07.mp3", [])
        write = ta_embed.TrackArtWrite(
            "07.mp3", (ta_embed.NewPicture("image/jpeg", b"x"),), ()
        )
        real = ta_embed.read_pictures
        calls: list[Path] = []

        def second_read_differs(path: Path) -> tuple[tuple[int, str, str, bytes], ...]:
            calls.append(path)
            return real(path) if len(calls) == 1 else ()

        with mock.patch.object(
            ta_embed, "read_pictures", side_effect=second_read_differs
        ):
            with self.assertRaises(PictureReadBackError):
                ta_embed.embed_track(track, write, _before(track))
        self.assertEqual(calls[-1], track)

    def test_read_pictures_of_an_untagged_file_is_empty(self) -> None:
        track = self.album / "08.mp3"
        track.write_bytes(af.AUDIO_FRAME)
        self.assertEqual(ta_embed.read_pictures(track), ())

    def test_a_failure_while_saving_removes_the_temp_and_keeps_the_original(
        self,
    ) -> None:
        track = af.write_mp3_with_pictures(self.album / "09.mp3", [])
        original = track.read_bytes()
        write = ta_embed.TrackArtWrite(
            "09.mp3", (ta_embed.NewPicture("image/jpeg", b"x"),), ()
        )
        with mock.patch.object(
            ta_embed.ts_apply, "fsync_file", side_effect=OSError("disk")
        ):
            with self.assertRaises(OSError):
                ta_embed.embed_track(track, write, _before(track))
        self.assertEqual(track.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in self.album.iterdir()), ["09.mp3"])

    def test_two_pictures_with_distinct_descriptions_are_both_written(self) -> None:
        track = af.write_mp3_with_pictures(self.album / "10.mp3", [])
        pair = (
            ta_embed.NewPicture("image/jpeg", b"a"),
            ta_embed.NewPicture("image/png", b"b", picture_type=4, description="back"),
        )
        ta_embed.embed_track(
            track, ta_embed.TrackArtWrite("10.mp3", pair, ()), _before(track)
        )
        self.assertEqual(
            ta_embed.read_pictures(track),
            ((3, "image/jpeg", "", b"a"), (4, "image/png", "back", b"b")),
        )


if __name__ == "__main__":
    unittest.main()
