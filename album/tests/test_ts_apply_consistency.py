"""Tests for `ts_apply`'s Entry 1B writes: frame updates, ID3v2.4, tails, renames."""

from __future__ import annotations

import dataclasses
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_consistency as tc  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_fields as tf  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as tts  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_version as ttv  # noqa: E402 - import follows src sys.path bootstrap

_MP3GAIN = ("MP3GAIN_MINMAX", b"000,210")


def _album(root: Path) -> Path:
    """Build a two-track album: a legacy v2.3 track and a misnamed v2.4 track."""
    album = root / "Artist" / "Album"
    fx.write_mp3(
        album / "1.mp3",
        {
            "TIT2": "song one (feat. Guest)",
            "TPE1": "Artist",
            "TPE2": "Artist",
            "TALB": "Album",
            "TRCK": "1",
            "TYER": "2001",
            "TDAT": "0403",
            "TCON": ["Rock", "Rock", "Pop"],
            "TENC": "LAME",
        },
        tail=fx.ape_tail([_MP3GAIN, ("Comment", b"x")]) + fx.id3v1_tail(),
        v2_version=3,
    )
    fx.write_mp3(
        album / "2.mp3",
        {
            "TIT2": "Two",
            "TPE1": "Other",
            "TPE2": "Artist",
            "TALB": "Album",
            "TRCK": "2",
            "TCMP": "0",
        },
    )
    return album


def _inspect(album: Path, rules_text: str) -> tuple[ti.TrackPlan, ...]:
    """Inspect the album's top-level MP3s as one album."""
    tracks = sorted(album.glob("*.mp3"))
    return ti.inspect_album(album, tracks, fx.rules(rules_text)).plans


def _entry(album: Path, plan: ti.TrackPlan) -> tr.ManifestTrack:
    """Build the manifest entry a backup would record for *plan*'s track."""
    rel = plan.path.relative_to(album).as_posix()
    return tr.ManifestTrack(path=rel, before=fx.before_for(plan.path))


def _only_plan(
    path: Path,
    *,
    updates: tuple[tc.FrameUpdate, ...] = (),
    rename_to: str | None = None,
) -> ti.TrackPlan:
    """Build a plan carrying only a hand-made consistency plan for *path*."""
    consistency = tc.TrackConsistencyPlan(
        path=path, rel_path=path.name, updates=updates, rename_to=rename_to
    )
    return ti.TrackPlan(path, (), (), consistency=consistency)


class StandardizeTests(unittest.TestCase):
    """The `tag_versions` fix: ID3v2.4, dates, genres, and filtered tails."""

    def test_v23_track_upgrades_and_keeps_only_gain_items(self) -> None:
        """v2.3 becomes v2.4, ID3v1 goes, APE keeps gain items, audio is untouched."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FULL_FIX_RULES)[0]
            mp3 = plan.path
            before = fx.before_for(mp3)
            original_tail = tts.read_tail_bytes(mp3, tts.slice_mp3(mp3))
            outcome = ta.apply_track(mp3, plan, before)
            after = tts.slice_mp3(mp3)
            tail = tts.read_tail_bytes(mp3, after)
            tag = fx.load_id3(mp3)
        self.assertEqual(outcome.status, tr.OutcomeStatus.CHANGED)
        self.assertEqual(after.audio_sha256, before.audio_sha256)
        self.assertFalse(after.has_id3v1)
        self.assertEqual(
            tail, ttv.filter_ape_tail(original_tail[: -len(fx.id3v1_tail())])
        )
        self.assertIn(b"MP3GAIN_MINMAX", tail)
        self.assertNotIn(b"Comment", tail)
        self.assertEqual(tag.version, (2, 4, 0))
        self.assertEqual(str(tag["TDRC"].text[0]), "2001-03-04")
        self.assertNotIn("TYER", tag)
        self.assertNotIn("TDAT", tag)
        self.assertEqual(tag["TCON"].text, ["Rock", "Pop"])
        self.assertEqual(tag["TIT2"].text, ["Song One"])
        self.assertEqual(tag["TRCK"].text, ["01/02"])
        self.assertNotIn("TENC", tag)
        self.assertIn("ID3v2.3 -> ID3v2.4", outcome.consistency_changes)
        self.assertIn("stripped the ID3v1 tail", outcome.consistency_changes)
        self.assertIn(
            "kept only MP3GAIN_* and REPLAYGAIN_* APEv2 items",
            outcome.consistency_changes,
        )

    def test_replaygain_ape_items_survive_the_tail_filter(self) -> None:
        """Regression: MP3Gain's REPLAYGAIN_* items, the only copy, are kept."""
        replay = [
            ("REPLAYGAIN_TRACK_GAIN", b"-6.5 dB"),
            ("REPLAYGAIN_TRACK_PEAK", b"0.98"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Artist" / "Album"
            mp3 = fx.write_mp3(
                album / "01 - Artist - Song.mp3",
                {"TIT2": "Song", "TPE1": "Artist", "TALB": "Album", "TRCK": "1"},
                tail=fx.ape_tail([_MP3GAIN, *replay, ("Comment", b"x")]),
            )
            plan = _inspect(album, fx.FULL_FIX_RULES)[0]
            outcome = ta.apply_track(mp3, plan, fx.before_for(mp3))
            tail = tts.read_tail_bytes(mp3, tts.slice_mp3(mp3))
        self.assertEqual(tail, fx.ape_tail([_MP3GAIN, *replay]))
        self.assertIn(
            "kept only MP3GAIN_* and REPLAYGAIN_* APEv2 items",
            outcome.consistency_changes,
        )

    def test_existing_tdrc_is_replaced_and_unusable_year_is_kept(self) -> None:
        """A consolidated date replaces TDRC; a TYER with no year survives the upgrade."""
        with tempfile.TemporaryDirectory() as tmp:
            dated = fx.write_mp3(
                Path(tmp) / "a.mp3",
                {"TDRC": "2001", "TYER": "2001", "TDAT": "0403"},
                v2_version=3,
            )
            odd = fx.write_mp3(Path(tmp) / "b.mp3", {"TYER": "soon"}, v2_version=3)
            plans = ti.inspect_album(
                Path(tmp), [dated, odd], fx.rules(fx.FULL_FIX_RULES)
            ).plans
            for plan in plans:
                ta.apply_track(plan.path, plan, fx.before_for(plan.path))
            self.assertEqual(fx.text_of(dated, "TDRC"), ["2001-03-04"])
            self.assertEqual(fx.text_of(odd, "TYER"), ["soon"])
            self.assertEqual(fx.load_id3(odd).version, (2, 4, 0))

    def test_tagless_track_loses_its_tail_without_gaining_a_tag(self) -> None:
        """No ID3v2 and an ID3v1 tail: the result is the bare audio."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(
                Path(tmp) / "raw.mp3",
                tail=fx.ape_tail([("Junk", b"1")]) + fx.id3v1_tail(),
            )
            (plan,) = ti.inspect_album(
                Path(tmp), [mp3], fx.rules(fx.FULL_FIX_RULES)
            ).plans
            outcome = ta.apply_track(mp3, plan, fx.before_for(mp3))
            self.assertEqual(mp3.read_bytes(), fx.AUDIO_FRAME)
        self.assertIn("stripped the APEv2 tail", outcome.consistency_changes)

    def test_report_tag_versions_refreshes_id3v1_and_keeps_ape(self) -> None:
        """R22: a text fix under `tag_versions = "report"` keeps v2.3 and the APEv2
        bytes, and refreshes the existing ID3v1 block from the new text."""
        rules_text = "schema = 1\n[consistency]\ntag_versions = 'report'\n"
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, rules_text)[0]
            original = tts.read_tail_bytes(plan.path, tts.slice_mp3(plan.path))
            ta.apply_track(plan.path, plan, fx.before_for(plan.path))
            after = tts.slice_mp3(plan.path)
            tail = tts.read_tail_bytes(plan.path, after)
            self.assertEqual(fx.load_id3(plan.path).version, (2, 3, 0))
            self.assertEqual(fx.text_of(plan.path, "TIT2"), ["song one"])
        v1_size = len(fx.id3v1_tail())
        self.assertTrue(after.has_id3v1)
        self.assertEqual(tail[:-v1_size], original[:-v1_size])
        self.assertTrue(tail[-v1_size + 3 :].startswith(b"song one\x00"))

    def test_unparseable_ape_is_kept_while_id3v1_is_stripped(self) -> None:
        """I1: under `fix`, an APEv2 tail the filter cannot parse is left as is."""
        bad_ape = fx.ape_tail([("K", b"v")])
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(
                Path(tmp) / "a.mp3", {"TIT2": "A"}, tail=bad_ape + fx.id3v1_tail()
            )
            (plan,) = ti.inspect_album(
                Path(tmp), [mp3], fx.rules(fx.FULL_FIX_RULES)
            ).plans
            outcome = ta.apply_track(mp3, plan, fx.before_for(mp3))
            after = tts.slice_mp3(mp3)
            tail = tts.read_tail_bytes(mp3, after)
        self.assertFalse(after.has_id3v1)
        self.assertEqual(tail, bad_ape)
        self.assertIn("stripped the ID3v1 tail", outcome.consistency_changes)

    def test_audio_change_aborts_and_cleans_both_temps(self) -> None:
        """A wrong audio hash on the spliced copy raises and leaves no temp file."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FULL_FIX_RULES)[0]
            raw = plan.path.read_bytes()
            before = dataclasses.replace(
                fx.before_for(plan.path), audio_sha256="0" * 64
            )
            with self.assertRaises(te.AudioChangedError):
                ta.apply_track(plan.path, plan, before)
            self.assertEqual(plan.path.read_bytes(), raw)
            self.assertEqual(
                sorted(p.name for p in album.iterdir()), ["1.mp3", "2.mp3"]
            )


class FrameUpdateTests(unittest.TestCase):
    """Album fixes: artist alignment, TCMP removal, new frames."""

    def test_album_fixes_write_and_remove_frames(self) -> None:
        """TPE1 aligns to TPE2 and `TCMP = 0` is removed."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FIX_NO_RENAME_RULES)[1]
            outcome = ta.apply_track(plan.path, plan, fx.before_for(plan.path))
            self.assertEqual(fx.text_of(plan.path, "TPE1"), ["Artist"])
            self.assertIsNone(fx.text_of(plan.path, "TCMP"))
        self.assertIn("TCMP: removed (was '0')", outcome.consistency_changes)

    def test_new_frame_on_a_tagless_track_creates_a_tag(self) -> None:
        """Setting TCMP on a file with no ID3v2 tag adds one; audio is unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "raw.mp3")
            update = tc.FrameUpdate("TCMP", "", "1")
            plan = _only_plan(mp3, updates=(update,))
            before = fx.before_for(mp3)
            ta.apply_track(mp3, plan, before)
            self.assertEqual(fx.text_of(mp3, "TCMP"), ["1"])
            self.assertEqual(tts.slice_mp3(mp3).audio_sha256, before.audio_sha256)

    def test_entry_1a_plan_on_a_tagless_track_is_refused(self) -> None:
        """Without Entry 1B writes, a track that lost its tag is an error."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "raw.mp3")
            removal = tf.FieldFinding("TENC", tf.FieldAction.REMOVE, "LAME")
            plan = ti.TrackPlan(mp3, (removal,), ())
            with self.assertRaises(te.TagSliceError):
                ta.apply_track(mp3, plan, fx.before_for(mp3))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["raw.mp3"])

    def test_stale_updates_leave_the_file_alone(self) -> None:
        """Updates already on disk, or removing an absent frame, change nothing."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "Same"})
            raw = mp3.read_bytes()
            updates = (
                tc.FrameUpdate("TIT2", "Same", "Same"),
                tc.FrameUpdate("TCMP", "0", "", remove=True),
            )
            outcome = ta.apply_track(
                mp3, _only_plan(mp3, updates=updates), fx.before_for(mp3)
            )
            self.assertEqual(mp3.read_bytes(), raw)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["a.mp3"])
        self.assertEqual(outcome.status, tr.OutcomeStatus.UNCHANGED)

    def test_entry_1a_rules_apply_is_byte_identical(self) -> None:
        """No `[consistency]`: an album plan writes exactly what a track plan writes."""
        with tempfile.TemporaryDirectory() as tmp:
            first = _album(Path(tmp) / "a")
            second = Path(tmp) / "b"
            shutil.copytree(first.parent.parent, second)
            second = second / "Artist" / "Album"
            rules = fx.rules(fx.ENTRY_1A_RULES)
            album_plans = _inspect(second, fx.ENTRY_1A_RULES)
            self.assertFalse(album_plans[1].needs_change)
            for track in sorted(first.glob("*.mp3")):
                plan = ti.inspect_track(track, rules)
                ta.apply_track(track, plan, fx.before_for(track))
            for plan in album_plans:
                ta.apply_track(plan.path, plan, fx.before_for(plan.path))
            for name in ("1.mp3", "2.mp3"):
                self.assertEqual(
                    (first / name).read_bytes(), (second / name).read_bytes()
                )


class RenameTests(unittest.TestCase):
    """`apply_manifest_track`: opt-in in-place renames, refusals, and no-ops."""

    def test_rename_follows_the_tag_write(self) -> None:
        """The track is retagged, renamed in place, and the entry records it."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FULL_FIX_RULES)[0]
            entry = ta.apply_manifest_track(album, _entry(album, plan), plan)
            target = album / "01 - Artist - Song One.mp3"
            self.assertTrue(target.is_file())
            self.assertFalse((album / "1.mp3").exists())
            self.assertEqual(fx.text_of(target, "TIT2"), ["Song One"])
        self.assertEqual(entry.renamed_to, "01 - Artist - Song One.mp3")
        assert entry.after is not None
        self.assertEqual(entry.after.status, tr.OutcomeStatus.CHANGED)
        self.assertIn(
            "renamed to 01 - Artist - Song One.mp3", entry.after.consistency_changes
        )

    def test_rename_alone_is_a_change(self) -> None:
        """Correct tags but a wrong name: only the rename happens (case-only too)."""
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "Disc 1"
            mp3 = fx.write_mp3(sub / "01 - artist - x.mp3", {"TIT2": "X"})
            raw = mp3.read_bytes()
            plan = _only_plan(mp3, rename_to="01 - Artist - X.mp3")
            entry = tr.ManifestTrack("Disc 1/01 - artist - x.mp3", fx.before_for(mp3))
            done = ta.apply_manifest_track(Path(tmp), entry, plan)
            self.assertEqual([p.name for p in sub.iterdir()], ["01 - Artist - X.mp3"])
            self.assertEqual((sub / "01 - Artist - X.mp3").read_bytes(), raw)
        self.assertEqual(done.renamed_to, "Disc 1/01 - Artist - X.mp3")
        assert done.after is not None
        self.assertEqual(done.after.status, tr.OutcomeStatus.CHANGED)

    def test_existing_target_refuses_the_rename_but_keeps_the_tags(self) -> None:
        """A file that appeared at the target after planning is never overwritten."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FULL_FIX_RULES)[0]
            blocker = album / "01 - Artist - Song One.mp3"
            blocker.write_bytes(b"keep me")
            entry = ta.apply_manifest_track(album, _entry(album, plan), plan)
            self.assertEqual(blocker.read_bytes(), b"keep me")
            self.assertEqual(fx.text_of(album / "1.mp3", "TIT2"), ["Song One"])
        self.assertIsNone(entry.renamed_to)
        assert entry.after is not None
        self.assertTrue(
            any("refused" in note for note in entry.after.consistency_changes)
        )

    def test_failed_replace_is_reported_not_raised(self) -> None:
        """An OS error during the move leaves the file in place and notes it."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            plan = _only_plan(mp3, rename_to="b.mp3")
            entry = tr.ManifestTrack("a.mp3", fx.before_for(mp3))
            with mock.patch.object(ta.os, "replace", side_effect=PermissionError("no")):
                done = ta.apply_manifest_track(Path(tmp), entry, plan)
            self.assertTrue(mp3.is_file())
        self.assertIsNone(done.renamed_to)
        assert done.after is not None
        self.assertEqual(done.after.status, tr.OutcomeStatus.UNCHANGED)

    def test_folder_sync_failure_after_the_move_still_records_it(self) -> None:
        """R21 narrowed again: once the file moved, `renamed_to` is always recorded."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            plan = _only_plan(mp3, rename_to="b.mp3")
            entry = tr.ManifestTrack("a.mp3", fx.before_for(mp3))
            with mock.patch.object(
                ta.ak_files, "sync_folder", side_effect=OSError("sync failed")
            ):
                done = ta.apply_manifest_track(Path(tmp), entry, plan)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["b.mp3"])
        self.assertEqual(done.renamed_to, "b.mp3")
        assert done.after is not None
        self.assertEqual(done.after.status, tr.OutcomeStatus.CHANGED)
        notes = done.after.consistency_changes
        self.assertFalse(any("refused" in note for note in notes))
        self.assertTrue(any("sync failed" in note for note in notes))

    def test_unsafe_target_is_refused_after_the_tag_write(self) -> None:
        """M3: a target that is not a plain filename is a noted refusal, not a raise."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            plan = _only_plan(mp3, rename_to="x/y.mp3")
            entry = tr.ManifestTrack("a.mp3", fx.before_for(mp3))
            done = ta.apply_manifest_track(Path(tmp), entry, plan)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["a.mp3"])
        self.assertIsNone(done.renamed_to)
        assert done.after is not None
        self.assertTrue(any("refused" in n for n in done.after.consistency_changes))

    def test_no_rename_without_opt_in_or_target(self) -> None:
        """`rename_tracks = false`, a plain plan, or a same-name target never move."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            plan = _inspect(album, fx.FIX_NO_RENAME_RULES)[0]
            entry = ta.apply_manifest_track(album, _entry(album, plan), plan)
            same = _only_plan(album / "2.mp3", rename_to="2.mp3")
            kept = ta.apply_manifest_track(album, _entry(album, same), same)
            plain = ti.TrackPlan(album / "2.mp3", (), ())
            untouched = ta.apply_manifest_track(album, _entry(album, plain), plain)
            self.assertEqual(
                sorted(p.name for p in album.iterdir()), ["1.mp3", "2.mp3"]
            )
        self.assertIsNone(entry.renamed_to)
        self.assertIsNone(kept.renamed_to)
        self.assertIsNone(untouched.renamed_to)

    def test_entry_without_backup_and_unsafe_names_are_refused(self) -> None:
        """No backup means no apply; a target with a separator is never used."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            plan = _only_plan(mp3, rename_to="b.mp3")
            with self.assertRaises(ValueError):
                ta.apply_manifest_track(
                    Path(tmp), tr.ManifestTrack("a.mp3", None), plan
                )
            for bad in ("", "..", "x/y.mp3"):
                with self.assertRaises(ValueError):
                    ta.rename_track(mp3, bad)


if __name__ == "__main__":
    unittest.main()
