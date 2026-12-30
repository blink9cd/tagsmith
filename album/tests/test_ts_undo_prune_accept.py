"""Unit tests for `ts_undo`, `ts_prune`, and `ts_accept`."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from mutagen.id3 import ID3, TENC, TIT2

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
from ak_layout import ToolLayout  # noqa: E402 - follows sys.path bootstrap
import ak_accept  # noqa: E402 - import follows src sys.path bootstrap
import ak_run_folders  # noqa: E402 - import follows src sys.path bootstrap
import run_lock  # noqa: E402 - import follows src sys.path bootstrap
import ts_accept as tac  # noqa: E402 - import follows src sys.path bootstrap
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_backup as tb  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_layout as tl  # noqa: E402 - import follows src sys.path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows src sys.path bootstrap
import ts_prune as tp  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_rules as tru  # noqa: E402 - import follows src sys.path bootstrap
import ts_undo as tu  # noqa: E402 - import follows src sys.path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Fixed UTC timestamp for deterministic run IDs in tests.
_NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def _ape_tail() -> bytes:
    """Build a valid APEv2 tag holding an `MP3GAIN_MINMAX` item."""
    body = struct.pack("<II", 7, 0) + b"MP3GAIN_MINMAX\x00" + b"000,210"
    footer = struct.pack("<8sIIII8s", b"APETAGEX", 2000, len(body) + 32, 1, 0, bytes(8))
    return body + footer


def _write_mp3(path: Path, *, frames: list[object], tail: bytes = b"") -> bytes:
    """Write a synthetic MP3 to *path* and return its exact original bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_AUDIO_FRAME)
    id3 = ID3()
    for frame in frames:
        id3.add(frame)
    id3.save(path, v2_version=3)
    if tail:
        with path.open("ab") as handle:
            handle.write(tail)
    return path.read_bytes()


def _rules_remove_tenc() -> tru.Rules:
    """Rules removing `TENC` and folding untypable characters."""
    return tru.parse_rules(
        'schema = 1\n[fields]\nremove = ["TENC"]\n[characters]\npreset = "keys_only"\n'
    )


def _backup_and_apply(
    album: Path, tracks: list[Path], rules: tru.Rules, now: datetime = _NOW
) -> tuple[Path, tr.Manifest]:
    """Back up and apply *rules* to *tracks*, marking the manifest complete."""
    plans = {mp3: ti.inspect_track(mp3, rules) for mp3 in tracks}
    run_dir, manifest = tb.back_up_album(album, tracks, plans, rules, now)
    updated: list[tr.ManifestTrack] = []
    for entry, mp3 in zip(manifest.tracks, tracks, strict=True):
        if entry.before is not None:
            outcome = ta.apply_track(mp3, plans[mp3], entry.before)
            updated.append(tr.ManifestTrack(entry.path, entry.before, outcome, False))
        else:
            updated.append(entry)
    done = tr.Manifest(
        run_id=manifest.run_id,
        state=tr.RunState.COMPLETE,
        rules_digest=manifest.rules_digest,
        tracks=tuple(updated),
    )
    tm.write_manifest(run_dir, done)
    return run_dir, done


class UndoTests(unittest.TestCase):
    """Lossless byte-for-byte undo and safety guards in `ts_undo`."""

    def test_undo_restores_byte_for_byte_identical_mp3_with_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            dirty = album / "01.mp3"
            clean = album / "02.mp3"
            orig_dirty = _write_mp3(
                dirty,
                frames=[
                    TIT2(encoding=3, text=["Cafe\u0301"]),
                    TENC(encoding=3, text=["X"]),
                ],
                tail=_ape_tail(),
            )
            orig_clean = _write_mp3(clean, frames=[TIT2(encoding=3, text=["Plain"])])
            run_dir, manifest = _backup_and_apply(
                album, [dirty, clean], _rules_remove_tenc()
            )
            self.assertNotEqual(dirty.read_bytes(), orig_dirty)

            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertFalse(report.has_errors)
            self.assertEqual(report.undone_count, 1)
            self.assertEqual(report.unchanged_count, 1)
            self.assertEqual(report.already_undone_count, 0)
            self.assertEqual(report.error_count, 0)
            self.assertEqual(report.changed_paths(album), (str(dirty.resolve()),))
            self.assertEqual(dirty.read_bytes(), orig_dirty)
            self.assertEqual(clean.read_bytes(), orig_clean)

            saved = tm.read_manifest(run_dir)
            self.assertEqual(saved.state, tr.RunState.UNDONE)

            # Second undo reports the restored track already undone and the clean track unchanged.
            again = tu.undo_run(album, run_dir, saved, newest=True)
            self.assertEqual(again.undone_count, 0)
            self.assertEqual(again.unchanged_count, 1)
            self.assertEqual(again.already_undone_count, 1)

    def test_undo_when_file_already_matches_before_sha_reports_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            orig = _write_mp3(track, frames=[TENC(encoding=3, text=["X"])])
            rules = _rules_remove_tenc()
            plans = {track: ti.inspect_track(track, rules)}
            run_dir, manifest = tb.back_up_album(album, [track], plans, rules, _NOW)
            # Track was never mutated after backup, so its bytes already match.
            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertFalse(report.has_errors)
            self.assertEqual(report.results[0].status, tu.UndoStatus.UNCHANGED)
            self.assertEqual(track.read_bytes(), orig)

    def test_undo_refuses_when_audio_payload_changed_out_of_band(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(
                track,
                frames=[TIT2(encoding=3, text=["Ok"]), TENC(encoding=3, text=["X"])],
            )
            run_dir, manifest = _backup_and_apply(album, [track], _rules_remove_tenc())
            # Corrupt the audio payload bytes after apply.
            mutated = bytearray(track.read_bytes())
            mutated[-1] ^= 0xFF
            track.write_bytes(bytes(mutated))

            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertTrue(report.has_errors)
            self.assertEqual(report.error_count, 1)
            self.assertEqual(report.results[0].status, tu.UndoStatus.ERROR)
            self.assertIn("audio payload changed", report.results[0].error or "")
            # Manifest stays COMPLETE because undo failed.
            self.assertEqual(tm.read_manifest(run_dir).state, tr.RunState.COMPLETE)

    def test_undo_refuses_when_backup_bytes_corrupted_or_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["X"])], tail=_ape_tail())
            run_dir, manifest = _backup_and_apply(album, [track], _rules_remove_tenc())
            before = manifest.tracks[0].before
            assert before is not None and before.head_backup is not None
            # Flip a byte in the head backup (same length, wrong SHA-256).
            head_file = run_dir / before.head_backup
            raw = bytearray(head_file.read_bytes())
            raw[-1] ^= 0x01
            head_file.write_bytes(bytes(raw))

            report = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertTrue(report.has_errors)
            self.assertIn("SHA-256", report.results[0].error or "")

            # Truncate the head backup (length mismatch).
            head_file.write_bytes(bytes(raw[:-2]))
            report2 = tu.undo_run(album, run_dir, manifest, newest=True)
            self.assertTrue(report2.has_errors)
            self.assertIn("length", report2.results[0].error or "")

    def test_undo_single_track_and_head_only_no_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            t1 = album / "01.mp3"
            t2 = album / "02.mp3"
            orig1 = _write_mp3(t1, frames=[TENC(encoding=3, text=["A"])])
            _write_mp3(t2, frames=[TENC(encoding=3, text=["B"])])
            run_dir, manifest = _backup_and_apply(album, [t1, t2], _rules_remove_tenc())

            report = tu.undo_run(album, run_dir, manifest, newest=True, track="01.mp3")
            self.assertFalse(report.has_errors)
            self.assertEqual(t1.read_bytes(), orig1)
            # Run is not yet UNDONE because 02.mp3 is still active.
            self.assertEqual(tm.read_manifest(run_dir).state, tr.RunState.COMPLETE)


class PruneTests(unittest.TestCase):
    """Prune adapter tests over `ts_prune`."""

    def test_prune_removes_undone_and_unfinished_and_keeps_newest_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            r1_dir, r1 = _backup_and_apply(album, [track], _rules_remove_tenc(), _NOW)
            tu.undo_run(album, r1_dir, r1, newest=True)

            # Second run stays active (COMPLETE).
            later = datetime(2026, 1, 15, 13, 0, 0, tzinfo=UTC)
            r2_dir, _ = _backup_and_apply(album, [track], _rules_remove_tenc(), later)
            # Unfinished backup folder (no manifest).
            unfinished = album / tl.RUN_FOLDER_NAME / "20260115T110000Z"
            unfinished.mkdir(parents=True)

            dry = tp.prune_album(album, dry_run=True, acquire_lock=run_lock.acquire)
            self.assertTrue(dry.dry_run)
            self.assertEqual(dry.removed, 2)
            self.assertEqual(dry.kept, 1)
            self.assertTrue(r1_dir.exists())

            real = tp.prune_album(album, dry_run=False, acquire_lock=run_lock.acquire)
            self.assertEqual(real.removed, 2)
            self.assertEqual(real.kept, 1)
            self.assertEqual(real.errors, 0)
            self.assertFalse(r1_dir.exists())
            self.assertFalse(unfinished.exists())
            self.assertTrue(r2_dir.exists())

    def test_prune_scan_and_no_run_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            report = tp.prune_album(album, dry_run=False, acquire_lock=run_lock.acquire)
            self.assertEqual(report.rows, ())
            parent = album / tl.RUN_FOLDER_NAME
            parent.mkdir()
            self.assertEqual(tp.scan(parent), ())


class AcceptTests(unittest.TestCase):
    """Accept judge and archival tests over `ts_accept`."""

    def test_accept_archives_manifests_and_removes_run_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            state = Path(tmp) / "state"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            run_dir, manifest = _backup_and_apply(album, [track], _rules_remove_tenc())
            manifest_raw = (run_dir / ak_run_folders.MANIFEST_NAME).read_bytes()
            env = {"XDG_STATE_HOME": str(state)}

            dry = tac.accept_album(
                album,
                dry_run=True,
                acquire_lock=run_lock.acquire,
                environ=env,
                now=_NOW,
            )
            self.assertTrue(dry.found)
            self.assertTrue(dry.dry_run)
            self.assertFalse(dry.refused)
            self.assertEqual(dry.runs, (manifest.run_id,))
            self.assertTrue((album / tl.RUN_FOLDER_NAME).exists())

            real = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ=env,
                now=_NOW,
            )
            self.assertTrue(real.ok)
            self.assertIsNotNone(real.records_dir)
            assert real.records_dir is not None
            self.assertTrue(
                real.records_dir.is_relative_to(state / "tagsmith" / "accepted")
            )
            self.assertEqual(
                (real.records_dir / f"{manifest.run_id}.json").read_bytes(),
                manifest_raw,
            )
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())

    def test_accept_no_run_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            report = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": tmp},
                now=_NOW,
            )
            self.assertFalse(report.found)
            self.assertTrue(report.ok)

    def test_accept_refuses_unfinished_runs_and_unknown_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            rules = _rules_remove_tenc()
            plans = {track: ti.inspect_track(track, rules)}
            # Run left in BACKED_UP state (unfinished).
            tb.back_up_album(album, [track], plans, rules, _NOW)
            # Unknown file, unknown directory, and non-manifest run folder inside .tagsmith/.
            run_parent = album / tl.RUN_FOLDER_NAME
            (run_parent / "stray.txt").write_text("x", encoding="utf-8", newline="\n")
            (run_parent / "not-a-run").mkdir()
            (run_parent / "20260115T110000Z").mkdir()
            # Unreadable manifest run folder.
            bad_run = run_parent / "20260115T100000Z"
            bad_run.mkdir()
            (bad_run / ak_run_folders.MANIFEST_NAME).write_text(
                "{", encoding="utf-8", newline="\n"
            )
            # Leftover .tagsmith.accepting sibling.
            (album / f"{tl.RUN_FOLDER_NAME}{ak_accept.ACCEPTING_SUFFIX}").mkdir()

            report = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": tmp},
                now=_NOW,
            )
            self.assertTrue(report.refused)
            self.assertFalse(report.ok)
            self.assertGreaterEqual(len(report.refusals), 5)
            self.assertTrue(run_parent.exists())

    def test_accept_refuses_oversized_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            _backup_and_apply(album, [track], _rules_remove_tenc())
            with mock.patch.object(tm, "MAX_MANIFEST_BYTES", 8):
                report = tac.accept_album(
                    album,
                    dry_run=False,
                    acquire_lock=run_lock.acquire,
                    environ={"XDG_STATE_HOME": tmp},
                    now=_NOW,
                )
            self.assertTrue(report.refused)
            self.assertTrue(any("size limit" in reason for reason in report.refusals))

    def test_accept_refuses_manifest_run_id_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            run_dir, manifest = _backup_and_apply(album, [track], _rules_remove_tenc())
            mismatched = run_dir.with_name("20260115T130000Z")
            run_dir.rename(mismatched)
            report = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": tmp},
                now=_NOW,
            )
            self.assertTrue(report.refused)
            self.assertTrue(
                any(
                    manifest.run_id in reason and "does not match folder name" in reason
                    for reason in report.refusals
                )
            )

    @mock.patch.object(ak_accept, "_KEEP_SHARED_LOCK", False)  # POSIX keeps lock
    def test_accept_windows_drop_lock_folder_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            state = Path(tmp) / "state"
            track = album / "01.mp3"
            _write_mp3(track, frames=[TENC(encoding=3, text=["A"])])
            _backup_and_apply(album, [track], _rules_remove_tenc())
            with mock.patch.object(ak_accept, "RENAMES_HELD_FOLDERS", False):
                report = tac.accept_album(
                    album,
                    dry_run=False,
                    acquire_lock=run_lock.acquire,
                    environ={"XDG_STATE_HOME": str(state)},
                    now=_NOW,
                )
            self.assertTrue(report.ok)
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())

    def test_accept_orphaned_accepting_leftover_cleaned_and_unsafe_refused(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            leftover = album / f"{tl.RUN_FOLDER_NAME}{ak_accept.ACCEPTING_SUFFIX}"
            leftover.mkdir()
            (leftover / "old.txt").write_text("x", encoding="utf-8", newline="\n")

            dry = tac.accept_album(
                album,
                dry_run=True,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": tmp},
                now=_NOW,
            )
            self.assertTrue(dry.found)
            self.assertTrue(dry.ok)
            self.assertTrue(leftover.exists())

            real = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": tmp},
                now=_NOW,
            )
            self.assertTrue(real.found)
            self.assertTrue(real.ok)
            self.assertFalse(leftover.exists())
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())

            # A non-directory at .tagsmith.accepting raises UnsafeAcceptingError.
            leftover.write_text("not a dir", encoding="utf-8", newline="\n")
            with self.assertRaises(ak_accept.UnsafeAcceptingError):
                tac.accept_album(
                    album,
                    dry_run=True,
                    acquire_lock=run_lock.acquire,
                    environ={"XDG_STATE_HOME": tmp},
                    now=_NOW,
                )


if __name__ == "__main__":
    unittest.main()


class AcceptIgnoredEntriesTest(unittest.TestCase):
    """An ignored entry is not a refusal; it is deleted with the folder and reported."""

    def test_accept_discards_an_ignored_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            layout = ToolLayout(
                tool_name="tagsmith-art",
                run_folder_name=".tagsmith-art",
                is_track_name=lambda n: n.endswith(".mp3"),
                lock_folder_name=".tagsmith",
                ignored_entries=frozenset({".proposal"}),
            )
            (album / ".tagsmith-art" / ".proposal").mkdir(parents=True)
            report = tac.accept_album(
                album,
                dry_run=False,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": str(album / "state")},
                now=datetime(2026, 12, 14, tzinfo=UTC),
                layout=layout,
            )
            self.assertEqual(report.refusals, ())
            self.assertEqual(report.discarded, (".proposal",))
            self.assertFalse((album / ".tagsmith-art").exists())

    def test_dry_run_reports_the_discarded_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            layout = ToolLayout(
                tool_name="tagsmith-art",
                run_folder_name=".tagsmith-art",
                is_track_name=lambda n: n.endswith(".mp3"),
                lock_folder_name=".tagsmith",
                ignored_entries=frozenset({".proposal"}),
            )
            (album / ".tagsmith-art" / ".proposal").mkdir(parents=True)
            report = tac.accept_album(
                album,
                dry_run=True,
                acquire_lock=run_lock.acquire,
                environ={"XDG_STATE_HOME": str(album / "state")},
                now=datetime(2026, 12, 14, tzinfo=UTC),
                layout=layout,
            )
            self.assertEqual(report.discarded, (".proposal",))
            self.assertTrue((album / ".tagsmith-art" / ".proposal").exists())
