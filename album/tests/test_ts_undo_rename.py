"""Round-trip tests: consistency apply with renames, then lossless `ts_undo.undo_run`."""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_backup as tb  # noqa: E402 - import follows src sys.path bootstrap
import ts_consistency as tc  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_track_locator as ttl  # noqa: E402 - import follows src sys.path bootstrap
import ts_undo as tu  # noqa: E402 - import follows src sys.path bootstrap

#: Fixed UTC timestamp for deterministic run IDs.
_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
_RENAMED = "01 - Artist - Song One.mp3"


def _legacy_album(root: Path) -> Path:
    """One ID3v2.3 track with an ID3v1 tail and a mixed APEv2 tail, badly named."""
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
        },
        tail=fx.ape_tail([("MP3GAIN_UNDO", b"+001,+001,N"), ("Junk", b"y")])
        + fx.id3v1_tail(),
        v2_version=3,
    )
    return album


def _apply(album: Path, plans: dict[Path, ti.TrackPlan]) -> tuple[Path, tr.Manifest]:
    """Back up and apply *plans* (with renames), recording a complete manifest."""
    tracks = sorted(plans)
    rules = fx.rules(fx.FULL_FIX_RULES)
    run_dir, manifest = tb.back_up_album(album, tracks, plans, rules, _NOW)
    entries = tuple(
        ta.apply_manifest_track(album, entry, plans[album / entry.path])
        if entry.before is not None
        else entry
        for entry in manifest.tracks
    )
    done = dataclasses.replace(manifest, state=tr.RunState.COMPLETE, tracks=entries)
    tm.write_manifest(run_dir, done)
    return run_dir, done


def _album_plans(album: Path) -> dict[Path, ti.TrackPlan]:
    """Inspect the album's MP3s under the full fix rules."""
    tracks = sorted(album.glob("*.mp3"))
    result = ti.inspect_album(album, tracks, fx.rules(fx.FULL_FIX_RULES))
    return {plan.path: plan for plan in result.plans}


def _crashed(manifest: tr.Manifest) -> tr.Manifest:
    """*manifest* as a crash between the move and its record leaves it.

    Every entry loses its `after` outcome and its `renamed_to`, the only state in
    which undo scans the folder.
    """
    tracks = tuple(
        dataclasses.replace(t, after=None, renamed_to=None) for t in manifest.tracks
    )
    return dataclasses.replace(manifest, tracks=tracks)


def _rename_plan(path: Path, rename_to: str) -> dict[Path, ti.TrackPlan]:
    """A plan that only renames *path*."""
    consistency = tc.TrackConsistencyPlan(path, path.name, rename_to=rename_to)
    return {path: ti.TrackPlan(path, (), (), consistency=consistency)}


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


class UndoRenameTests(unittest.TestCase):
    """`undo_run` puts every renamed track back, byte for byte, at its old name."""

    def test_v23_rename_round_trip_restores_name_and_every_byte(self) -> None:
        """ID3v2.3 + ID3v1 + APE come back exactly, under the original name."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _legacy_album(Path(tmp))
            original = (album / "1.mp3").read_bytes()
            run_dir, manifest = _apply(album, _album_plans(album))
            self.assertEqual(manifest.tracks[0].renamed_to, _RENAMED)
            self.assertEqual(fx.load_id3(album / _RENAMED).version, (2, 4, 0))
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual(sorted(p.name for p in album.glob("*.mp3")), ["1.mp3"])
            self.assertEqual((album / "1.mp3").read_bytes(), original)
            self.assertEqual(tm.read_manifest(run_dir).state, tr.RunState.UNDONE)
        self.assertEqual(report.undone_count, 1)
        self.assertEqual(report.results[0].path, "1.mp3")

    def test_rename_only_and_case_only_renames_are_undone(self) -> None:
        """Identical bytes still move back; a case-only rename reverses too."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            mp3 = fx.write_mp3(album / "01 - a - b.mp3", {"TIT2": "b"})
            original = mp3.read_bytes()
            run_dir, manifest = _apply(album, _rename_plan(mp3, "01 - A - B.mp3"))
            self.assertEqual(manifest.tracks[0].renamed_to, "01 - A - B.mp3")
            report = tu.undo_run(
                album, run_dir, manifest, newest=True, track="01 - A - B.mp3"
            )
            self.assertEqual([p.name for p in album.glob("*.mp3")], ["01 - a - b.mp3"])
            self.assertEqual((album / "01 - a - b.mp3").read_bytes(), original)
        self.assertEqual(report.results[0].status, tu.UndoStatus.UNDONE)

    def test_reoccupied_original_name_is_refused(self) -> None:
        """A new file at the original name is never overwritten."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _legacy_album(Path(tmp))
            run_dir, manifest = _apply(album, _album_plans(album))
            (album / "1.mp3").write_bytes(b"newcomer")
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual((album / "1.mp3").read_bytes(), b"newcomer")
            self.assertTrue((album / _RENAMED).is_file())
        self.assertTrue(report.has_errors)
        self.assertIn("1.mp3", report.results[0].error or "")

    def test_interrupted_undo_resumes_from_restored_bytes(self) -> None:
        """Bytes restored under the new name but not yet moved: undo finishes the move."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _legacy_album(Path(tmp))
            original = (album / "1.mp3").read_bytes()
            run_dir, manifest = _apply(album, _album_plans(album))
            (album / _RENAMED).write_bytes(original)
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual((album / "1.mp3").read_bytes(), original)
            self.assertFalse((album / _RENAMED).exists())
        self.assertEqual(report.results[0].status, tu.UndoStatus.UNDONE)

    def test_missing_renamed_file_is_an_error(self) -> None:
        """A renamed track that vanished is refused by its recorded name."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _legacy_album(Path(tmp))
            run_dir, manifest = _apply(album, _album_plans(album))
            (album / _RENAMED).unlink()
            report = tu.undo_run(album, run_dir, manifest, newest=True)
        self.assertTrue(report.has_errors)
        self.assertIn(_RENAMED, report.results[0].error or "")


class UndoRecoveryTests(unittest.TestCase):
    """Undo finds a track that a crash or a hand left somewhere else."""

    def _applied(self, tmp: str) -> tuple[Path, Path, tr.Manifest, bytes]:
        """Apply the legacy album with its rename; return its pieces and old bytes."""
        album = _legacy_album(Path(tmp))
        original = (album / "1.mp3").read_bytes()
        run_dir, manifest = _apply(album, _album_plans(album))
        return album, run_dir, manifest, original

    def test_track_moved_back_by_hand_is_restored_in_place(self) -> None:
        """(a) The renamed file is back at its old name with new tags."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, original = self._applied(tmp)
            (album / _RENAMED).replace(album / "1.mp3")
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual((album / "1.mp3").read_bytes(), original)
        self.assertEqual(report.results[0].status, tu.UndoStatus.UNDONE)

    def test_already_restored_track_drops_only_an_identical_leftover(self) -> None:
        """(2) Restored bytes at the old name: an identical copy goes, another stays.

        With no leftover at all (a crash right after the move back) undo just ends.
        """
        for leftover, kept in (("absent", False), ("same", False), ("junk", True)):
            with self.subTest(leftover), tempfile.TemporaryDirectory() as tmp:
                album, run_dir, manifest, original = self._applied(tmp)
                renamed = album / _RENAMED
                (album / "1.mp3").write_bytes(original)
                if leftover == "absent":
                    renamed.unlink()
                else:
                    renamed.write_bytes(original if leftover == "same" else b"junk")
                report = tu.undo_run(album, run_dir, manifest, newest=True)
                self.assertEqual((album / "1.mp3").read_bytes(), original)
                self.assertEqual(renamed.exists(), kept)
                (result,) = report.results
                self.assertEqual(result.status, tu.UndoStatus.UNDONE)
                self.assertEqual(result.note is not None, kept)

    def test_unrecorded_rename_is_found_by_its_audio(self) -> None:
        """(b) No `renamed_to` in the manifest: the folder scan finds the track."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, original = self._applied(tmp)
            lost = _crashed(manifest)
            (album / "junk.mp3").write_bytes(b"ID3\x03\x00\x00\xff\xff\xff\xff")
            (album / "notes.txt").write_bytes(b"x")
            (album / "folder.mp3").mkdir()
            _symlink_or_skip(self, album / "link.mp3", album / _RENAMED)
            report = tu.undo_run(album, run_dir, lost, newest=True)
            self.assertEqual((album / "1.mp3").read_bytes(), original)
            self.assertFalse((album / _RENAMED).exists())
        self.assertEqual(report.results[0].status, tu.UndoStatus.UNDONE)

    def test_two_audio_matches_are_refused(self) -> None:
        """(c) More than one candidate: undo never guesses."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, _ = self._applied(tmp)
            lost = _crashed(manifest)
            (album / "copy.mp3").write_bytes((album / _RENAMED).read_bytes())
            report = tu.undo_run(album, run_dir, lost, newest=True)
            self.assertFalse((album / "1.mp3").exists())
        self.assertTrue(report.has_errors)
        error = report.results[0].error or ""
        self.assertIn("more than one", error)
        # The refusal names every candidate, so a manual recovery is possible.
        self.assertIn("copy.mp3", error)
        self.assertIn(_RENAMED, error)

    def test_recorded_entry_never_adopts_an_unrelated_same_audio_file(self) -> None:
        """A completed entry never scans, so it is MISSING."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, _ = self._applied(tmp)
            self.assertIsNotNone(manifest.tracks[0].after)
            other = album / "unrelated.mp3"
            (album / _RENAMED).replace(other)
            kept = other.read_bytes()
            located = ttl.TrackLocator(album, manifest.tracks).locate(
                manifest.tracks[0]
            )
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual(other.read_bytes(), kept)
            self.assertFalse((album / "1.mp3").exists())
        self.assertEqual(located.kind, ttl.LocationKind.MISSING)
        self.assertEqual(report.results[0].status, tu.UndoStatus.ERROR)


def _two_track_run(
    root: Path, second_audio: bytes = fx.AUDIO_FRAME, *, second_dirty: bool = True
) -> tuple[Path, Path, tr.Manifest, dict[str, bytes]]:
    """Apply field/text rules to two tracks (same audio unless told otherwise).

    Track 2 carries no `TENC`, so it stays clean (no backup), when *second_dirty*
    is False.
    """
    album = root / "A"
    fx.write_mp3(album / "1.mp3", {"TIT2": "1", "TENC": "LAME"})
    second = {"TIT2": "2", "TENC": "LAME"} if second_dirty else {"TIT2": "2"}
    fx.write_mp3(album / "2.mp3", second, audio=second_audio)
    original = {p.name: p.read_bytes() for p in album.glob("*.mp3")}
    rules = fx.rules(fx.ENTRY_1A_RULES)
    tracks = sorted(album.glob("*.mp3"))
    plans = {p.path: p for p in ti.inspect_album(album, tracks, rules).plans}
    run_dir, manifest = _apply(album, plans)
    return album, run_dir, manifest, original


class SharedAudioTests(unittest.TestCase):
    """A scan never takes another entry's file or a shared audio."""

    def test_deleted_track_sharing_audio_is_refused_and_its_twin_restored(self) -> None:
        """Two tracks with one audio, one deleted: track 2 survives intact."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, original = _two_track_run(Path(tmp))
            (album / "1.mp3").unlink()
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual([p.name for p in album.glob("*.mp3")], ["2.mp3"])
            self.assertEqual((album / "2.mp3").read_bytes(), original["2.mp3"])
        one, two = report.results
        self.assertEqual(one.status, tu.UndoStatus.ERROR)
        self.assertEqual(two.status, tu.UndoStatus.UNDONE)

    def test_unclaimed_copy_of_shared_audio_is_never_guessed(self) -> None:
        """A hand-renamed track whose audio another entry shares is refused."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, original = _two_track_run(Path(tmp))
            moved = album / "x.mp3"
            (album / "1.mp3").replace(moved)
            kept = moved.read_bytes()
            report = tu.undo_run(album, run_dir, _crashed(manifest), newest=True)
            self.assertEqual(moved.read_bytes(), kept)
            self.assertEqual((album / "2.mp3").read_bytes(), original["2.mp3"])
        self.assertIn("refusing to guess", report.results[0].error or "")
        self.assertEqual(report.results[1].status, tu.UndoStatus.UNDONE)

    def test_scan_ignores_a_file_another_entry_claims(self) -> None:
        """Track 1's audio under track 2's name is never moved to track 1."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, _ = _two_track_run(
                Path(tmp), second_audio=fx.AUDIO_FRAME * 2
            )
            stray = (album / "1.mp3").read_bytes()
            (album / "1.mp3").unlink()
            (album / "2.mp3").write_bytes(stray)
            report = tu.undo_run(album, run_dir, _crashed(manifest), newest=True)
            self.assertEqual((album / "2.mp3").read_bytes(), stray)
            self.assertFalse((album / "1.mp3").exists())
        self.assertTrue(all(r.status is tu.UndoStatus.ERROR for r in report.results))


class ClaimedNameTests(unittest.TestCase):
    """Names another entry renamed to, and clean tracks' audio."""

    def test_original_name_taken_by_another_rename_is_not_in_place(self) -> None:
        """1->9 and 2->1, then 9.mp3 is deleted; track 2 must survive."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            one = fx.write_mp3(album / "1.mp3", {"TIT2": "one"})
            two = fx.write_mp3(album / "2.mp3", {"TIT2": "two"})
            original_two = two.read_bytes()
            plans = {**_rename_plan(one, "9.mp3"), **_rename_plan(two, "1.mp3")}
            run_dir, manifest = _apply(album, plans)
            self.assertEqual(
                [t.renamed_to for t in manifest.tracks], ["9.mp3", "1.mp3"]
            )
            (album / "9.mp3").unlink()
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertEqual([p.name for p in album.glob("*.mp3")], ["2.mp3"])
            self.assertEqual(two.read_bytes(), original_two)
        first, second = report.results
        self.assertEqual(first.status, tu.UndoStatus.ERROR)
        self.assertEqual(second.status, tu.UndoStatus.UNDONE)

    def test_copy_of_a_clean_track_sharing_audio_is_not_taken(self) -> None:
        """A clean track's audio counts, so its hand-made copy is never FOUND."""
        with tempfile.TemporaryDirectory() as tmp:
            album, run_dir, manifest, _ = _two_track_run(Path(tmp), second_dirty=False)
            self.assertIsNone(manifest.tracks[1].before)
            copy = album / "copy.mp3"
            copy.write_bytes((album / "2.mp3").read_bytes())
            kept = copy.read_bytes()
            (album / "1.mp3").unlink()
            report = tu.undo_run(album, run_dir, _crashed(manifest), newest=True)
            self.assertEqual(copy.read_bytes(), kept)
            self.assertFalse((album / "1.mp3").exists())
        self.assertIn("refusing to guess", report.results[0].error or "")


class TrackLocatorTests(unittest.TestCase):
    """`ts_track_locator.TrackLocator` on its own."""

    def test_missing_folder_and_settled_entries(self) -> None:
        """A vanished folder is MISSING; undone or clean entries stay as recorded."""
        before = tr.TrackBefore("a" * 64, "b" * 64, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            locator = ttl.TrackLocator(Path(tmp), ())
            gone = locator.locate(tr.ManifestTrack("Disc 9/x.mp3", before))
            done = tr.ManifestTrack("y.mp3", before, undone=True, renamed_to="z.mp3")
            settled = locator.locate(done)
            again = locator.locate(tr.ManifestTrack("Disc 9/x.mp3", before))
        self.assertEqual(gone, ttl.Location("Disc 9/x.mp3", ttl.LocationKind.MISSING))
        self.assertIs(again, gone)
        self.assertEqual(settled.kind, ttl.LocationKind.RECORDED)
        self.assertEqual(settled.rel, "z.mp3")

    def test_unreadable_clean_track_adds_no_audio(self) -> None:
        """A clean entry whose file is gone counts nothing, so one copy is FOUND."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            copy = fx.write_mp3(album / "copy.mp3", {"TIT2": "x"})
            before = fx.before_for(copy)
            entries = (
                tr.ManifestTrack("1.mp3", before),
                tr.ManifestTrack("2.mp3", None),
            )
            found = ttl.TrackLocator(album, entries).locate(entries[0])
        self.assertEqual(found, ttl.Location("copy.mp3", ttl.LocationKind.FOUND))

    def test_two_names_of_one_file_are_renamed_not_restored(self) -> None:
        """Both names reaching one file is RENAMED, never RESTORED with a leftover.

        A case-only rename on a case-insensitive disk leaves the original name
        reaching the renamed file, whose bytes match the backup when the plan only
        renamed. A hard link builds that same state on any filesystem, so the check
        runs on a case-sensitive one too, where the case-only names would be two files.
        """
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            mp3 = fx.write_mp3(album / "1.mp3", {"TIT2": "b"})
            _, manifest = _apply(album, _rename_plan(mp3, "2.mp3"))
            try:
                (album / "1.mp3").hardlink_to(album / "2.mp3")
            except PermissionError:
                self.skipTest("hard links are blocked in this sandbox environment")
            entry = manifest.tracks[0]
            located = ttl.TrackLocator(album, manifest.tracks).locate(entry)
        self.assertEqual(located, ttl.Location("2.mp3", ttl.LocationKind.RENAMED))


if __name__ == "__main__":
    unittest.main()
