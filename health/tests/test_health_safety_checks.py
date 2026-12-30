"""Regression tests for health peer-run guards, stale gain markers, genres, and integrity."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from mutagen.apev2 import APEv2
from mutagen.id3 import ID3, TCON, TIT2

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import th_gain as tg  # noqa: E402 - import follows src bootstrap
import th_genres as tge  # noqa: E402 - import follows src bootstrap
import th_integrity as ti  # noqa: E402 - import follows src bootstrap
import th_report as tr  # noqa: E402 - import follows src bootstrap
import ts_layout  # noqa: E402 - import follows src bootstrap
from ts_health_rules import GenreRules  # noqa: E402 - import follows src bootstrap

#: Minimal valid MPEG1 Layer3 silent frame: 128 kbps, 44.1 kHz (417 bytes).
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Minimal valid MPEG1 Layer3 silent frame: 320 kbps, 44.1 kHz (1044 bytes).
_FRAME_320 = b"\xff\xfb\xe0\x00" + bytes(1040)


def _write_mp3(path: Path, genre: str | None = None) -> Path:
    """Write a minimal MP3 at *path* with optional `TCON` frame."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME * 4)
    if genre is not None:
        tags = ID3()
        tags.add(TIT2(encoding=3, text=[path.stem]))
        tags.add(TCON(encoding=3, text=[genre]))
        tags.save(path, v2_version=4)
    return path


def _make_pending_peer_run(album: Path, folder_name: str, run_id: str) -> Path:
    """Create an un-accepted peer run folder with a minimal complete manifest."""
    run_dir = album / folder_name / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # Write a track with before != None and undone = False so it is genuinely pending.
    manifest = {
        "schema": 2,
        "run_id": run_id,
        "started_at": "2026-12-27T12:00:00Z",
        "rules_digest": "0" * 64,
        "state": "complete",
        "tracks": [
            {
                "path": "01.mp3",
                "before": {
                    "file_sha256": "a" * 64,
                    "audio_sha256": "b" * 64,
                    "head_len": 0,
                    "tail_len": 0,
                },
                "undone": False,
            }
        ],
    }
    (run_dir / "manifest.json").write_bytes(json.dumps(manifest).encode("utf-8"))
    return run_dir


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


class TestGainPeerGuardAndStalePending(unittest.TestCase):
    """Peer-run refusal and stale `pending.json` cleanup/verification in `th_gain`."""

    def test_apply_and_undo_refuse_when_peer_run_is_pending(self) -> None:
        for folder_name in (
            ts_layout.RUN_FOLDER_NAME,
            ts_layout.ART_RUN_FOLDER_NAME,
            ts_layout.IDENTIFY_RUN_FOLDER_NAME,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                album = Path(tmp).resolve()
                t1 = _write_mp3(album / "01.mp3")
                _make_pending_peer_run(album, folder_name, "20261227T120000Z")

                called = False

                def fail_runner(
                    _args: Sequence[str], _timeout: float
                ) -> tuple[int, bytes, bytes]:
                    nonlocal called
                    called = True
                    return 0, b"", b""

                applied = tg.apply_album_gain(
                    album,
                    [t1],
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=fail_runner,
                )
                self.assertEqual(applied.status, "error", msg=folder_name)
                self.assertIn("audio_sha256", applied.detail or "")
                self.assertFalse(called)
                self.assertFalse(
                    (album / ".tagsmith-health" / "gain" / "pending.json").exists()
                )

                # Create a pending gain marker and verify undo also refuses.
                marker = album / ".tagsmith-health" / "gain" / "pending.json"
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_bytes(
                    json.dumps({"pending": True, "tracks": ["01.mp3"]}).encode("utf-8")
                )
                undone = tg.undo_album_gain(
                    album,
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=fail_runner,
                )
                self.assertEqual(undone.status, "error", msg=folder_name)
                self.assertIn("audio_sha256", undone.detail or "")
                self.assertFalse(called)
                self.assertTrue(marker.is_file())

    def test_apply_and_undo_refuse_when_genre_run_is_pending_or_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", "Punk-Pop")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            applied_genres = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(applied_genres.status, "changed")

            called = False

            def fail_runner(
                _args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                nonlocal called
                called = True
                return 0, b"", b""

            applied = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fail_runner,
            )
            self.assertEqual(applied.status, "error")
            self.assertIn("genres", applied.detail or "")
            self.assertIn("audio_sha256", applied.detail or "")
            self.assertFalse(called)

            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(
                json.dumps({"pending": True, "tracks": ["01.mp3"]}).encode("utf-8")
            )
            undone = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fail_runner,
            )
            self.assertEqual(undone.status, "error")
            self.assertIn("genres", undone.detail or "")
            self.assertFalse(called)

            # Corrupt newer genre manifest also causes refusal rather than silent bypass.
            bad_dir = album / ".tagsmith-health" / "genres" / "99991231T235959Z"
            bad_dir.mkdir(parents=True, exist_ok=True)
            (bad_dir / "manifest.json").write_bytes(b"{corrupt")
            corrupt_res = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fail_runner,
            )
            self.assertEqual(corrupt_res.status, "error")
            self.assertIn("corrupt", corrupt_res.detail or "")
            self.assertFalse(called)

            # Symlinked .tagsmith-health/gain/ is refused by _pending_marker_path.
            (bad_dir / "manifest.json").unlink()
            bad_dir.rmdir()
            for child in list((album / ".tagsmith-health" / "genres").iterdir()):
                if child.is_dir():
                    import shutil

                    shutil.rmtree(child)
            other = album.parent / "other_gain"
            other.mkdir(exist_ok=True)
            gain_dir = album / ".tagsmith-health" / "gain"
            if gain_dir.exists():
                import shutil

                shutil.rmtree(gain_dir)
            _symlink_or_skip(self, gain_dir, other)
            with self.assertRaises(tg.ak_run_folders.RunFolderLinkError):
                tg.apply_album_gain(
                    album,
                    [t1],
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=fail_runner,
                )

    def test_failed_apply_removes_stale_pending_when_no_track_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")
            marker = album / ".tagsmith-health" / "gain" / "pending.json"

            err = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (1, b"", b"boom\n"),
            )
            self.assertEqual(err.status, "error")
            self.assertFalse(marker.exists())

    def test_failed_apply_keeps_pending_when_track_was_partially_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")
            marker = album / ".tagsmith-health" / "gain" / "pending.json"

            def partial_fail(
                _args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                ape = APEv2()
                ape["MP3GAIN_UNDO"] = "+002,+002,N"
                ape.save(t1)
                return 1, b"", b"crashed mid-album\n"

            err = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=partial_fail,
            )
            self.assertEqual(err.status, "error")
            self.assertTrue(marker.is_file())

    def test_undo_reports_unchanged_when_mp3gain_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            _write_mp3(album / "01.mp3")
            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(
                json.dumps({"pending": True, "tracks": ["01.mp3"]}).encode("utf-8")
            )
            res = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(res.status, "unchanged")
            self.assertEqual(res.track_paths, ())
            self.assertFalse(marker.exists())
            self.assertIsNone(tg._file_sha256(album / "missing.mp3"))


class TestGenresPeerGuardAndPartialUndo(unittest.TestCase):
    """Peer-run guard, no empty run dir on total failure, and partial undo tracking."""

    def test_apply_refuses_when_peer_run_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", "Punk-Pop")
            orig = t1.read_bytes()
            _make_pending_peer_run(album, ts_layout.RUN_FOLDER_NAME, "20261227T120000Z")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            res = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(res.status, "error")
            self.assertEqual(t1.read_bytes(), orig)
            self.assertFalse((album / ".tagsmith-health" / "genres").exists())

    def test_undo_refuses_when_newer_peer_run_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", "Punk-Pop")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            applied = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(applied.status, "changed")
            # Create a newer peer run in .tagsmith-art/.
            _make_pending_peer_run(
                album, ts_layout.ART_RUN_FOLDER_NAME, "99991231T235959Z"
            )
            undone = tge.undo_album_genres(album)
            self.assertEqual(undone.status, "error")
            self.assertIn("undo those first", undone.errors[0][1])

    def test_apply_removes_empty_run_dir_when_all_tracks_fail_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", "Punk-Pop")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            with mock.patch.object(
                tge, "_backup_track_tags", side_effect=OSError("disk full")
            ):
                res = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(res.status, "error")
            genres_root = album / ".tagsmith-health" / "genres"
            run_dirs = list(genres_root.iterdir()) if genres_root.is_dir() else []
            self.assertEqual(run_dirs, [])

    def test_partial_undo_marks_only_succeeded_tracks_undone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", "Punk-Pop")
            t2 = _write_mp3(album / "02.mp3", "Punk-Pop")
            orig_t1 = t1.read_bytes()
            orig_t2 = t2.read_bytes()
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            applied = tge.apply_album_genres(album, [t1, t2], rules)
            self.assertEqual(applied.status, "changed")

            # Corrupt t2's backup so t1 succeeds and t2 fails during undo.
            genres_root = album / ".tagsmith-health" / "genres"
            run_dir = next(genres_root.iterdir())
            manifest_path = run_dir / "manifest.json"
            doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            t2_head = run_dir / doc["tracks"][1]["head_backup"]
            saved_t2_head = t2_head.read_bytes()
            t2_head.write_bytes(b"short")

            partial = tge.undo_album_genres(album)
            self.assertEqual(partial.status, "undone")
            self.assertEqual(partial.changed_tracks, (t1,))
            self.assertEqual(len(partial.errors), 1)
            self.assertEqual(t1.read_bytes(), orig_t1)

            after_partial = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(after_partial["state"], "applied")
            self.assertTrue(after_partial["tracks"][0].get("undone"))
            self.assertFalse(after_partial["tracks"][1].get("undone", False))

            # Repair t2's backup and retry undo: t1 is skipped as already undone, t2 restores.
            t2_head.write_bytes(saved_t2_head)
            retried = tge.undo_album_genres(album)
            self.assertEqual(retried.status, "undone")
            self.assertEqual(retried.changed_tracks, (t2,))
            self.assertEqual(retried.unchanged_count, 1)
            self.assertEqual(retried.errors, ())
            self.assertEqual(t2.read_bytes(), orig_t2)
            final_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(final_doc["state"], "undone")


class TestIntegrityAllWindowFailures(unittest.TestCase):
    """Fake-320 check reports `error` instead of `ok` when all windows fail/timeout."""

    def test_all_windows_timeout_or_oserror_returns_error_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            track = Path(tmp) / "hi.mp3"
            track.write_bytes(_FRAME_320 * 400)

            def timeout_runner(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                if "null" in args:
                    return 0, b"", b""
                raise subprocess.TimeoutExpired(list(args), timeout_s)

            res_to = ti.check_track_integrity(
                track, which=lambda _: "/fake/ffmpeg", run_ffmpeg=timeout_runner
            )
            self.assertEqual(res_to.status, "error")
            self.assertIn("timed out", res_to.detail or "")

            def os_runner(
                args: Sequence[str], _timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                if "null" in args:
                    return 0, b"", b""
                raise OSError("spawn failed")

            res_os = ti.check_track_integrity(
                track, which=lambda _: "/fake/ffmpeg", run_ffmpeg=os_runner
            )
            self.assertEqual(res_os.status, "error")
            self.assertIn("spawn failed", res_os.detail or "")

            summary = tr.ScanSummary(
                target=Path(tmp),
                checks=("integrity",),
                album_count=1,
                integrity=(res_to,),
            )
            self.assertTrue(summary.has_errors)
            self.assertEqual(summary.error_count, 1)
            self.assertIn("· errors 1", tr.scan_counts_line(summary))
            payload = json.loads(tr.format_scan_json(summary))
            self.assertEqual(payload["counts"]["errors"], 1)


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
