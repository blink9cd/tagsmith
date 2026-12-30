"""Undo never overwrites a track changed after the run; other frames survive apply."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_hashes  # noqa: E402 - import follows the src sys.path bootstrap
import ts_manifest  # noqa: E402 - import follows the album src sys.path bootstrap
import ts_undo  # noqa: E402 - import follows the album src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from apply_case import _Base  # noqa: E402 - beside this module
from mutagen.id3 import COMM, ID3, TIT2, TXXX  # noqa: E402 - mutagen is a project dependency
from ts_records import OutcomeStatus  # noqa: E402 - import follows the src sys.path bootstrap


class OtherFramesTest(_Base):
    def test_every_non_picture_frame_survives_an_apply(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        path = self.album / "01.mp3"
        id3 = ID3(path)
        id3.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=["-6.5 dB"]))
        id3.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=["0.98"]))
        id3.add(COMM(encoding=3, lang="eng", desc="", text=["a comment"]))
        id3.save(path, v2_version=4)

        def frames() -> dict[str, str]:
            return {k: v.pprint() for k, v in ID3(path).items() if k[:4] != "APIC"}

        before = frames()
        self.assertIn("TXXX:REPLAYGAIN_TRACK_GAIN", before)
        report = self._apply()
        self.assertEqual(report.outcomes[0][1].status, OutcomeStatus.CHANGED)
        self.assertEqual(frames(), before)


class ChangedSinceTest(_Base):
    def _applied(
        self, names: tuple[str, ...] = ("01.mp3", "02.mp3")
    ) -> dict[str, bytes]:
        # Tracks here share their audio, which a rename search cannot tell apart, so the
        # rename cases apply to one track.
        cover = af.png_bytes(32, 32, text="scan")
        for name in names:
            self._mp3(name, [(3, "image/png", cover, "")])
        self._snap_before = self._snapshot()
        self._apply()
        return self._snapshot()

    def _edit(self, name: str) -> None:
        path = self.album / name
        id3 = ID3(path)
        id3.add(TIT2(encoding=3, text=["Edited later"]))
        id3.save(path, v2_version=4)

    def test_a_track_edited_after_the_run_is_left_alone_and_reported(self) -> None:
        self._applied()
        self._edit("01.mp3")
        edited = (self.album / "01.mp3").read_bytes()
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertTrue(undo.has_errors)
        self.assertEqual((self.album / "01.mp3").read_bytes(), edited)
        messages = [r.error for r in undo.tracks.results if r.error]
        self.assertTrue(any("changed since the run; left alone" in m for m in messages))
        self.assertEqual(undo.changed_paths(self.album), (str(self.album / "02.mp3"),))
        self.assertEqual(
            (self.album / "02.mp3").read_bytes(), self._snap_before["02.mp3"]
        )
        # Only the restored track is marked done: the held one keeps the run pending.
        run_dir = next((self.album / ".tagsmith-art").iterdir())
        manifest = ts_manifest.read_manifest(run_dir)
        self.assertEqual(
            {e.path: e.undone for e in manifest.tracks},
            {"01.mp3": False, "02.mp3": True},
        )
        self.assertNotEqual(manifest.state.value, "undone")

    def _crash_before_record(self, name: str) -> None:
        """Forget track *name*'s outcome, as a kill between its write and record does."""
        run_dir = next((self.album / ".tagsmith-art").iterdir())
        manifest = ts_manifest.read_manifest(run_dir)
        tracks = tuple(
            dataclasses.replace(t, after=None) if t.path == name else t
            for t in manifest.tracks
        )
        ts_manifest.write_manifest(
            run_dir, dataclasses.replace(manifest, tracks=tracks)
        )

    def test_a_track_renamed_and_edited_after_the_run_is_held(self) -> None:
        self._applied(("01.mp3",))
        self._crash_before_record("01.mp3")
        (self.album / "01.mp3").rename(self.album / "Renamed.mp3")
        self._edit("Renamed.mp3")
        edited = (self.album / "Renamed.mp3").read_bytes()
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertTrue(undo.has_errors)
        self.assertEqual((self.album / "Renamed.mp3").read_bytes(), edited)
        messages = [r.error for r in undo.tracks.results if r.error]
        self.assertTrue(any("changed since the run" in m for m in messages))

    def test_a_track_only_renamed_after_the_run_still_restores(self) -> None:
        self._applied(("01.mp3",))
        self._crash_before_record("01.mp3")
        (self.album / "01.mp3").rename(self.album / "Renamed.mp3")
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors, undo.tracks.results)
        self.assertEqual(
            (self.album / "01.mp3").read_bytes(), self._snap_before["01.mp3"]
        )

    def test_a_recorded_track_renamed_and_edited_is_never_overwritten(self) -> None:
        self._applied(("01.mp3",))
        (self.album / "01.mp3").rename(self.album / "Renamed.mp3")
        self._edit("Renamed.mp3")
        edited = (self.album / "Renamed.mp3").read_bytes()
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertTrue(undo.has_errors)
        self.assertEqual((self.album / "Renamed.mp3").read_bytes(), edited)

    def test_a_kill_at_the_replace_leaves_a_cleanly_undoable_track(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        self._mp3("01.mp3", [(3, "image/png", cover, "")])
        before = self._snapshot()
        real = ta_embed.os.replace

        def dying(src: Any, dst: Any) -> None:
            if str(dst).endswith(".mp3"):
                raise OSError("killed at the replace")
            real(src, dst)

        with mock.patch.object(ta_embed.os, "replace", dying):
            self._apply()
        run_dir = next((self.album / ".tagsmith-art").iterdir())
        self.assertIn("01.mp3", ta_hashes.read_after(run_dir))
        self.assertEqual(self._snapshot(), before)
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_a_failing_hash_recorder_stops_the_run_with_the_track_untouched(
        self,
    ) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/png", cover, "")])
        before = self._snapshot()
        broken = ta_hashes.HashRecordError("cannot record 01.mp3's hash")
        with mock.patch.object(ta_hashes, "record_after", side_effect=broken):
            report = self._apply()
        self.assertIn("cannot record", report.record_error or "")
        self.assertEqual(report.outcomes, ())
        self.assertEqual(report.not_reached, ("01.mp3", "02.mp3"))
        self.assertEqual(self._snapshot(), before)

    def test_a_reverted_edit_is_undone_by_a_second_undo(self) -> None:
        after = self._applied()
        self._edit("01.mp3")
        ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        (self.album / "01.mp3").write_bytes(after["01.mp3"])
        again = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(again.has_errors)
        self.assertEqual(self._snapshot()["01.mp3"], self._snap_before["01.mp3"])

    def test_a_track_whose_write_never_happened_is_handled_cleanly(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/png", cover, "")])
        before = self._snapshot()
        real = ta_embed.embed_track
        calls: list[Path] = []

        def interrupted(
            path: Path, write: ta_embed.TrackArtWrite, state: object, *rest: object
        ) -> object:
            calls.append(path)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(path, write, state, *rest)  # type: ignore[arg-type]

        with mock.patch.object(ta_embed, "embed_track", interrupted):
            self._apply()
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_a_hash_that_cannot_be_recorded_stops_the_run(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/png", cover, "")])
        before = self._snapshot()
        real = ta_hashes.ak_files.write_confirmed

        def full(path: Path, data: bytes) -> None:
            if path.name == ta_hashes.HASHES_FILE:
                raise OSError("full")
            real(path, data)

        with mock.patch.object(ta_hashes.ak_files, "write_confirmed", full):
            report = self._apply()
        self.assertIn("full", report.record_error or "")
        self.assertEqual(report.not_reached, ("01.mp3", "02.mp3"))
        self.assertEqual(self._snapshot()["01.mp3"], before["01.mp3"])

    def test_a_track_that_cannot_be_hashed_stops_the_run(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        with mock.patch.object(ta_hashes, "file_digests", return_value=None):
            report = self._apply()
        self.assertIn("01.mp3", report.record_error or "")

    def test_a_missing_or_malformed_hash_record_means_changed(self) -> None:
        run_dir = self.album / "run"
        run_dir.mkdir()
        self.assertEqual(ta_hashes.read_after(run_dir), {})
        (run_dir / ta_hashes.HASHES_FILE).write_text(
            "[1]", encoding="utf-8", newline="\n"
        )
        self.assertEqual(ta_hashes.read_after(run_dir), {})
        (run_dir / ta_hashes.HASHES_FILE).write_text(
            '{"schema": 99, "after": {"a.mp3": "x"}}', encoding="utf-8", newline="\n"
        )
        self.assertEqual(ta_hashes.read_after(run_dir), {})
        missing = self.album / "gone.mp3"
        self.assertIsNone(ta_hashes.changed_since(missing, "a", "b"))

    def test_a_cut_short_undo_stops_and_names_what_it_did_not_reach(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        self._mp3("02.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        self._apply()
        real = ts_undo.undo_run
        for cut in (
            {"interrupted": True, "not_reached": ("01.mp3",)},
            {"record_error": "no space"},
        ):

            def stopped(*args: Any, _cut: dict[str, Any] = cut, **kwargs: Any) -> Any:
                return dataclasses.replace(real(*args, **kwargs), **_cut)

            with mock.patch.object(ts_undo, "undo_run", stopped):
                report = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
            self.assertTrue(report.has_errors)
            if "interrupted" in cut:
                self.assertEqual(report.tracks.not_reached, ("01.mp3", "02.mp3"))

    def test_undo_art_refuses_when_newer_genre_run_pending(self) -> None:
        import ts_errors

        self._applied(("01.mp3",))
        genre_run = self.album / ".tagsmith-health" / "genres" / "20991231T235959Z"
        genre_run.mkdir(parents=True)
        (genre_run / "manifest.json").write_text(
            '{"state": "applied", "tracks": []}\n', encoding="utf-8", newline="\n"
        )
        with self.assertRaises(ts_errors.PeerRunNewerError) as stop:
            ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertIn(".tagsmith-health/genres", str(stop.exception))


class SharedDigestSeamTest(_Base):
    def test_patching_the_art_digest_reaches_the_changed_since_check(self) -> None:
        track = self.album / "01.mp3"
        with mock.patch.object(ta_hashes, "file_digests", return_value=("x", "y")):
            self.assertEqual(
                ta_hashes.changed_since(track, "a", "b"), ta_hashes.HELD_MESSAGE
            )
