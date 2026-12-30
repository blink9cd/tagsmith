"""Tests for health report escaping, integrity guards, gain markers, and genres."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_HEALTH = _HERE.parent
sys.path[:0] = [str(_HEALTH), str(_HEALTH / "src")]

import th_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ak_exit  # noqa: E402 - follows th_located bootstrap
import health  # noqa: E402 - follows sys.path bootstrap
import th_action  # noqa: E402 - follows th_located bootstrap
import th_duplicates  # noqa: E402 - follows th_located bootstrap
import th_gain  # noqa: E402 - follows th_located bootstrap
import th_genres  # noqa: E402 - follows th_located bootstrap
import th_integrity  # noqa: E402 - follows th_located bootstrap
import th_report  # noqa: E402 - follows th_located bootstrap
import ts_rules  # noqa: E402 - follows th_located bootstrap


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


class _NullLock:
    """No-op lock for in-process health action tests."""

    def release(self) -> None:
        """Release the no-op lock."""


class HealthEdgeGuardsTest(unittest.TestCase):
    """Verify report escaping, decode guards, gain markers, and genre error paths."""

    def test_report_text_escapes_ansi_and_newlines(self) -> None:
        scan = th_report.ScanSummary(
            target=Path("/tmp/lib"),
            checks=("integrity",),
            album_count=1,
            integrity=(
                th_integrity.TrackIntegrity(
                    path=Path("bad\x1b[31m\nfake counts.mp3"),
                    status="corrupt",
                    bitrate_kbps=128,
                    detail="err\x1b[0m\nline2",
                ),
            ),
        )
        scan_text = th_report.format_scan_text(scan)
        self.assertNotIn("\x1b", scan_text)
        self.assertEqual(len(scan_text.splitlines()), 2)

        action = th_report.ActionSummary(
            mode="apply",
            target=Path("/tmp/lib"),
            checks=("gain",),
            dry_run=False,
            changed_count=0,
            unchanged_count=0,
            error_count=1,
            errors=("boom\x1b[31m\nchanged 99",),
        )
        action_text = th_report.format_action_text(action)
        self.assertNotIn("\x1b", action_text)
        self.assertEqual(len(action_text.splitlines()), 2)

    def test_changed_list_write_failure_returns_exit_code_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            album.mkdir()
            track = album / "01.mp3"
            track.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 413)
            # Point --changed-list at a directory so saving fails.
            bad_list = root / "is_dir"
            bad_list.mkdir()
            wiring = health.Wiring(
                environ={"XDG_CONFIG_HOME": str(root / "cfg")},
                which=lambda _name: None,
                run_command=lambda _args, _t: (0, b"", b""),
                acquire_lock=lambda _p: _NullLock(),
            )
            with mock.patch.object(health, "_write_stdout"):
                code = health.main(
                    [
                        "--album",
                        str(album),
                        "--mode",
                        "apply",
                        "--check",
                        "genres",
                        "--changed-list",
                        str(bad_list),
                    ],
                    wiring=wiring,
                )
            self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)

    def test_full_decode_uses_vn_and_returns_error_on_timeout_and_oserror(self) -> None:
        seen_args: list[list[str]] = []

        def ok_runner(args: Sequence[str], _timeout: float) -> tuple[int, bytes, bytes]:
            seen_args.append(list(args))
            return 0, b"", b""

        res = th_integrity._run_full_decode(
            Path("01.mp3"), "ffmpeg", 320, 5.0, ok_runner
        )
        self.assertIsNone(res)
        self.assertIn("-vn", seen_args[0])

        def timeout_runner(
            args: Sequence[str], timeout: float
        ) -> tuple[int, bytes, bytes]:
            raise subprocess.TimeoutExpired(list(args), timeout)

        res_to = th_integrity._run_full_decode(
            Path("01.mp3"), "ffmpeg", 320, 5.0, timeout_runner
        )
        assert res_to is not None
        self.assertEqual(res_to.status, "error")

        def os_runner(
            _args: Sequence[str], _timeout: float
        ) -> tuple[int, bytes, bytes]:
            raise OSError("cannot exec")

        res_os = th_integrity._run_full_decode(
            Path("01.mp3"), "ffmpeg", 320, 5.0, os_runner
        )
        assert res_os is not None
        self.assertEqual(res_os.status, "error")

    def test_errored_paths_subtracted_from_unchanged_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            t1 = album / "01.mp3"
            t1.write_bytes(b"")
            with (
                mock.patch.object(
                    th_action,
                    "_run_album_gain",
                    return_value=th_gain.AlbumGainAction(
                        album=album,
                        status="unchanged",
                        track_paths=(t1,),
                    ),
                ),
                mock.patch.object(
                    th_action,
                    "_run_album_genres",
                    return_value=th_genres.AlbumGenreAction(
                        album=album,
                        status="error",
                        changed_tracks=(),
                        unchanged_count=0,
                        errors=(("01.mp3", "corrupt tag"),),
                    ),
                ),
            ):
                summary = th_action.execute_actions(
                    mode="apply",
                    target=album,
                    is_library=False,
                    checks=("gain", "genres"),
                    dry_run=False,
                    progress_lines=False,
                    changed_list=None,
                    album_tracks=[(album, (t1,))],
                    initial_errors=[],
                    rules=ts_rules.default_rules(),
                    which=lambda _n: None,
                    run_command=lambda _a, _t: (0, b"", b""),
                    acquire_lock=lambda _p: _NullLock(),
                    notice=lambda _s: None,
                )
            self.assertEqual(summary.unchanged_count, 0)
            self.assertEqual(summary.error_count, 1)

    def test_oversized_duplicate_cluster_returns_tag_only_without_extract(self) -> None:
        limit = getattr(th_duplicates, "MAX_CONFIRM_CLUSTER_SIZE", 32)
        cluster = tuple(
            th_duplicates.TrackMeta(
                album_dir=Path("alb"),
                path=Path(f"t{i}.mp3"),
                artist="Artist",
                title="Title",
                norm_artist="artist",
                norm_title="title",
                duration_s=180.0,
            )
            for i in range(limit + 1)
        )
        called = False

        def fail_extract(_meta: th_duplicates.TrackMeta) -> None:
            nonlocal called
            called = True
            return None

        groups = th_duplicates._confirm_cluster(
            cluster, "fpcalc", fail_extract, lambda _a, _b: 1.0
        )
        self.assertFalse(called)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].match_kind, "tag_only")

    def test_genres_root_refuses_symlinked_health_dir(self) -> None:
        import ak_run_folders
        import th_genres_io

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "real"
            target.mkdir()
            album = root / "album"
            album.mkdir()
            _symlink_or_skip(
                self,
                album / th_genres_io.HEALTH_DIR_NAME,
                target,
                target_is_directory=True,
            )
            with self.assertRaises(ak_run_folders.RunFolderLinkError):
                th_genres_io.genres_root(album)

    def test_health_defensive_branches(self) -> None:
        import numpy as np
        import th_action
        import th_genres
        import th_genres_io
        import th_integrity
        import ts_rules
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "alb"
            album.mkdir()
            t1 = album / "01.mp3"
            t1.write_bytes(b"\xff\xfb\x90\x00" + bytes(413))
            # th_genres_io: invalid types in manifest
            with self.assertRaises(ValueError):
                th_genres_io._read_backup_bytes(root, 123, 0, "head", "01.mp3")
            with self.assertRaises(ValueError):
                th_genres_io._expect_str({}, "path", "ctx")
            with (
                mock.patch.object(
                    th_genres_io.ts_tag_slice,
                    "slice_mp3",
                    return_value=mock.Mock(file_sha256="now", audio_sha256="aud"),
                ),
                self.assertRaises(ValueError),
            ):
                th_genres_io.restore_one_track(
                    album,
                    root,
                    {
                        "path": "01.mp3",
                        "file_sha256_before": "before",
                        "audio_sha256": "aud",
                        "file_sha256_after": 123,
                    },
                )
            # th_action: album-level genre error ("", msg)
            act = th_genres.AlbumGenreAction(
                album=album, status="error", errors=(("", "pending run"),)
            )
            with mock.patch.object(th_action, "_run_album_genres", return_value=act):
                summary = th_action.execute_actions(
                    mode="apply",
                    target=album,
                    is_library=False,
                    checks=("genres",),
                    dry_run=False,
                    progress_lines=False,
                    changed_list=None,
                    album_tracks=[(album, (t1,))],
                    initial_errors=(),
                    rules=ts_rules.default_rules(),
                    which=lambda _n: None,
                    run_command=lambda _a, _t: (0, b"", b""),
                    acquire_lock=lambda _p: mock.Mock(),
                    notice=lambda _s: None,
                )
            self.assertEqual(summary.error_count, 1)
            # th_genres: _rewrite_tcon returning None cleans up orphan backup
            rules = ts_rules.GenreRules(mapping={"Rock": "Indie"})
            with (
                mock.patch.object(
                    th_genres, "_find_dirty_tracks", return_value=([t1], [], 0)
                ),
                mock.patch.object(
                    th_genres.ts_undo_state, "pending_halves", return_value=()
                ),
                mock.patch.object(
                    th_genres,
                    "_backup_track_tags",
                    return_value={"audio_sha256": "a", "head_backup": "h.bin"},
                ),
                mock.patch.object(th_genres, "_rewrite_tcon", return_value=None),
            ):
                res = th_genres.apply_album_genres(
                    album, (t1,), rules, acquire_lock=lambda _p: mock.Mock()
                )
            self.assertEqual(res.status, "unchanged")
            # th_integrity: partial window failure returns error
            pcm = (np.ones(th_integrity.FFT_SIZE * 2, dtype="<f4") * 0.01).tobytes()
            calls = 0

            def mixed_runner(
                _args: object, _timeout: float
            ) -> tuple[int, bytes, bytes]:
                nonlocal calls
                calls += 1
                return (0, pcm, b"") if calls == 1 else (1, b"", b"boom")

            integ = th_integrity._check_fake_320(
                t1, "ffmpeg", 320, 44100, 120.0, 16000, 10.0, mixed_runner
            )
            self.assertEqual(integ.status, "error")

    def test_apply_gain_keeps_marker_when_pre_hash_is_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = album / "01.mp3"
            t1.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 413)
            with mock.patch.object(th_gain, "_file_sha256", return_value=None):
                res = th_gain.apply_album_gain(
                    album,
                    [t1],
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=lambda _a, _t: (1, b"", b"boom"),
                    acquire_lock=lambda _p: _NullLock(),
                )
            self.assertEqual(res.status, "error")
            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            self.assertTrue(marker.is_file())

    def test_pending_peer_error_does_not_duplicate_genres(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            genres_dir = album / ".tagsmith-health" / "genres"
            genres_dir.mkdir(parents=True)
            with (
                mock.patch.object(
                    th_gain.ts_undo_state, "pending_halves", return_value=("genres",)
                ),
                mock.patch.object(
                    th_gain.th_genres_io,
                    "newest_pending_run",
                    return_value=genres_dir / "20261224T120000Z",
                ),
            ):
                err = th_gain._pending_peer_error(album)
            assert err is not None
            self.assertIn("pending genres run(s)", err)
            self.assertNotIn("genres, genres", err)

            with (
                mock.patch.object(
                    th_gain.ts_undo_state, "pending_halves", return_value=()
                ),
                mock.patch.object(
                    th_gain.th_genres_io,
                    "newest_pending_run",
                    return_value=genres_dir / "20261224T120000Z",
                ),
            ):
                err2 = th_gain._pending_peer_error(album)
            assert err2 is not None
            self.assertIn("pending genres run(s)", err2)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
