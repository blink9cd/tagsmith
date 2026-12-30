"""Unit tests for `th_gain` (APEv2 gain scan, mp3gain apply, and undo)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

from mutagen.apev2 import APEv2

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "src")]

import th_gain as tg  # noqa: E402 - import follows src bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _write_mp3(path: Path, ape_tags: dict[str, str] | None = None) -> Path:
    """Write a minimal MP3 at *path*, optionally with APEv2 tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME * 4)
    if ape_tags is not None:
        tags = APEv2()
        for key, value in ape_tags.items():
            tags[key] = value
        tags.save(path)
    return path


def _symlink_or_skip(case: unittest.TestCase, link: Path, target: Path | str) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class TestScanAlbumGain(unittest.TestCase):
    """APEv2 scanning for unprocessed, ok, clip_limited, wrong_target, and error."""

    def test_empty_tracks_is_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = tg.scan_album_gain(Path(tmp), [])
            self.assertEqual(res.status, "ok")
            self.assertEqual(res.track_count, 0)

    def test_missing_ape_or_missing_keys_is_unprocessed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            t1 = _write_mp3(album / "01.mp3")
            res = tg.scan_album_gain(album, [t1], target_db=99.0)
            self.assertEqual(res.status, "unprocessed")

            # Has REPLAYGAIN_ALBUM_GAIN but missing MP3GAIN_UNDO.
            t2 = _write_mp3(
                album / "02.mp3",
                {"REPLAYGAIN_ALBUM_GAIN": "-10.00 dB", "REPLAYGAIN_ALBUM_PEAK": "0.8"},
            )
            res2 = tg.scan_album_gain(album, [t2], target_db=99.0)
            self.assertEqual(res2.status, "unprocessed")

            # Unparseable or non-finite gain string is treated as unprocessed.
            for bad_gain in ("bad dB", "nan dB", "inf dB", "-inf dB"):
                t3 = _write_mp3(
                    album / "03.mp3",
                    {"MP3GAIN_UNDO": "+002,+002,N", "REPLAYGAIN_ALBUM_GAIN": bad_gain},
                )
                res3 = tg.scan_album_gain(album, [t3], target_db=99.0)
                self.assertEqual(res3.status, "unprocessed")

            # Non-finite peak is ignored (treated as None, not clip-limited).
            t4 = _write_mp3(
                album / "04.mp3",
                {
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-5.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "inf",
                },
            )
            res4 = tg.scan_album_gain(album, [t4], target_db=99.0)
            self.assertEqual(res4.status, "wrong_target")
            self.assertIsNone(res4.album_peak)

    def test_ok_within_step_tolerance_multi_track_and_no_db_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            # implied_db = 89.0 - (-9.5) = 98.5 -> within 1.5 of 99.0.
            t1 = _write_mp3(
                album / "01.mp3",
                {
                    "MP3GAIN_UNDO": "+003,+003,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-9.50",
                    "REPLAYGAIN_ALBUM_PEAK": "invalid-peak",
                },
            )
            t2 = _write_mp3(
                album / "02.mp3",
                {
                    "MP3GAIN_UNDO": "+003,+003,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-9.50 dB",
                },
            )
            res = tg.scan_album_gain(album, [t1, t2], target_db=99.0)
            self.assertEqual(res.status, "ok")
            self.assertAlmostEqual(res.implied_db or 0.0, 98.5, places=2)
            self.assertIsNone(res.album_peak)

    def test_clip_limited_is_recognized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            # Exact MP3Gain step peak factor is 2**0.25 (~1.189207), not 10**(1.5/20) (~1.188502).
            # At peak = 0.8410: 0.8410 * 2**0.25 = 1.00012 > 1.0 (clip_limited),
            # whereas 0.8410 * 10**(1.5/20) = 0.99953 <= 1.0 (would be wrong_target).
            t1 = _write_mp3(
                album / "01.mp3",
                {
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-5.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.841000",
                },
            )
            res = tg.scan_album_gain(album, [t1], target_db=99.0)
            self.assertEqual(res.status, "clip_limited")

    def test_wrong_target_when_not_clip_limited_or_too_loud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            # implied_db = 94.0 (< 99.0 - 1.5), peak = 0.50 -> headroom exists.
            t1 = _write_mp3(
                album / "01.mp3",
                {
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-5.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.500000",
                },
            )
            res = tg.scan_album_gain(album, [t1], target_db=99.0)
            self.assertEqual(res.status, "wrong_target")

            # Too loud (implied 103.0 > 99.0 + 1.5) even with high peak -> wrong_target.
            t2 = _write_mp3(
                album / "02.mp3",
                {
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-14.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.950000",
                },
            )
            res2 = tg.scan_album_gain(album, [t2], target_db=99.0)
            self.assertEqual(res2.status, "wrong_target")

    def test_missing_file_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            res = tg.scan_album_gain(album, [album / "missing.mp3"], target_db=99.0)
            self.assertEqual(res.status, "error")


class TestApplyAndUndoAlbumGain(unittest.TestCase):
    """Apply (with dry-run, lock, marker) and undo via injected mp3gain seam."""

    def test_apply_and_undo_round_trip(self) -> None:
        calls: list[list[str]] = []

        def fake_mp3gain(
            args: Sequence[str], timeout_s: float
        ) -> tuple[int, bytes, bytes]:
            calls.append(list(args))
            if "-u" in args:
                for raw in args[2:]:
                    tags = APEv2(Path(raw))
                    tags.delete(Path(raw))
            else:
                for raw in args[5:]:
                    tags = APEv2()
                    tags["MP3GAIN_UNDO"] = "+003,+003,N"
                    tags["REPLAYGAIN_ALBUM_GAIN"] = "-10.00 dB"
                    tags.save(Path(raw))
            return 0, b"", b""

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")
            t2 = _write_mp3(album / "02.mp3")

            # Dry run does not call mp3gain or write pending.json.
            dry = tg.apply_album_gain(
                album,
                [t1, t2],
                target_db=99.0,
                dry_run=True,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fake_mp3gain,
            )
            self.assertEqual(dry.status, "would_change")
            self.assertEqual(calls, [])
            self.assertFalse(
                (album / ".tagsmith-health" / "gain" / "pending.json").exists()
            )

            # Real apply writes pending.json BEFORE invoking mp3gain -a -k -d 10.
            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker_existed_during_call = False

            def checking_mp3gain(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                nonlocal marker_existed_during_call
                marker_existed_during_call = marker.is_file()
                return fake_mp3gain(args, timeout_s)

            applied = tg.apply_album_gain(
                album,
                [t1, t2],
                target_db=99.0,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=checking_mp3gain,
            )
            self.assertEqual(applied.status, "changed")
            self.assertTrue(marker_existed_during_call)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:5], ["/fake/mp3gain", "-a", "-k", "-d", "10"])
            self.assertTrue(marker.is_file())
            payload = json.loads(marker.read_text(encoding="utf-8"))
            self.assertTrue(payload["pending"])
            self.assertEqual(payload["tracks"], ["01.mp3", "02.mp3"])
            self.assertEqual(payload["prior_undo"], {"01.mp3": None, "02.mp3": None})

            # Undo runs mp3gain -u and clears pending.json.
            undone = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fake_mp3gain,
            )
            self.assertEqual(undone.status, "undone")
            self.assertEqual(calls[1][:2], ["/fake/mp3gain", "-u"])
            self.assertFalse(marker.exists())

            # Second undo is a clean unchanged no-op.
            again = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fake_mp3gain,
            )
            self.assertEqual(again.status, "unchanged")

    def test_apply_already_ok_and_unreadable_track(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(
                album / "01.mp3",
                {
                    "MP3GAIN_UNDO": "+003,+003,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-10.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.80",
                },
            )
            res_ok = tg.apply_album_gain(album, [t1], target_db=99.0)
            self.assertEqual(res_ok.status, "unchanged")

            res_err = tg.apply_album_gain(album, [album / "missing.mp3"])
            self.assertEqual(res_err.status, "error")

    def test_missing_mp3gain_raises_on_apply_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")
            with self.assertRaises(tg.MissingToolError):
                tg.apply_album_gain(album, [t1], which=lambda _: None)

            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b'{"pending": true, "tracks": ["01.mp3"]}')
            with self.assertRaises(tg.MissingToolError):
                tg.undo_album_gain(album, which=lambda _: None)

    def test_mp3gain_failure_empty_stderr_timeout_and_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")

            err = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (1, b"", b"\nboom\n"),
            )
            self.assertEqual(err.status, "error")
            self.assertIn("boom", err.detail or "")

            err_empty = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (3, b"", b"   \n"),
            )
            self.assertEqual(err_empty.status, "error")
            self.assertIn("code 3", err_empty.detail or "")

            def raise_to(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise subprocess.TimeoutExpired(list(args), timeout_s)

            to = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=raise_to,
            )
            self.assertEqual(to.status, "error")
            self.assertIn("timed out", to.detail or "")

            def raise_os(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise OSError("exec failed")

            os_err = tg.apply_album_gain(
                album,
                [t1],
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=raise_os,
            )
            self.assertEqual(os_err.status, "error")
            self.assertIn("exec failed", os_err.detail or "")

    def test_symlink_refused_and_undo_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "album"
            t1 = _write_mp3(album / "01.mp3")
            other = root / "other"
            other.mkdir()
            _symlink_or_skip(self, album / ".tagsmith-health", other)
            with self.assertRaises(tg.ak_run_folders.RunFolderLinkError):
                tg.apply_album_gain(
                    album,
                    [t1],
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=lambda _a, _t: (0, b"", b""),
                )
            (album / ".tagsmith-health").unlink()

            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True)

            # Corrupt JSON marker.
            marker.write_bytes(b"{not json")
            r_corrupt = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_corrupt.status, "error")

            # pending: false -> unchanged.
            marker.write_bytes(b'{"pending": false, "tracks": ["01.mp3"]}')
            r_not_pending = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_not_pending.status, "unchanged")

            # Empty tracks list.
            marker.write_bytes(b'{"pending": true, "tracks": []}')
            r_empty = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_empty.status, "error")

            # Non-string track entry.
            marker.write_bytes(b'{"pending": true, "tracks": [123]}')
            r_nonstr = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_nonstr.status, "error")

            # Path traversal outside album.
            marker.write_bytes(b'{"pending": true, "tracks": ["../escape.mp3"]}')
            r_esc = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_esc.status, "error")

            # Missing track file.
            marker.write_bytes(b'{"pending": true, "tracks": ["gone.mp3"]}')
            r_gone = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(r_gone.status, "error")

            # Valid marker but mp3gain -u fails.
            marker.write_bytes(b'{"pending": true, "tracks": ["01.mp3"]}')
            r_fail = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (1, b"", b"undo failed\n"),
            )
            self.assertEqual(r_fail.status, "error")
            self.assertIn("undo failed", r_fail.detail or "")

            # Direct _load_pending_tracks on missing file and directory (OSError).
            self.assertIsNone(tg._load_pending(album, album / "nope.json"))
            dir_marker = album / "dir_marker"
            dir_marker.mkdir()
            self.assertIsInstance(tg._load_pending(album, dir_marker), str)

    def test_undo_preserves_prior_mp3gain_history_via_inverse_steps(self) -> None:
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            # Track had prior user MP3Gain (+2 steps) at wrong target (94 dB).
            t1 = _write_mp3(
                album / "01.mp3",
                {
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-5.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.50",
                },
            )

            def apply_runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                calls.append(list(args))
                # Real mp3gain.c stores running inverse offset: undo_after = undo_before - applied.
                # Prior +2 with +3 applied -> undo_after = 2 - 3 = -1.
                tags = APEv2(t1)
                tags["MP3GAIN_UNDO"] = "-001,-001,N"
                tags["REPLAYGAIN_ALBUM_GAIN"] = "-9.50 dB"
                tags.save(t1)
                return 0, b"", b""

            applied = tg.apply_album_gain(
                album,
                [t1],
                target_db=99.0,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=apply_runner,
            )
            self.assertEqual(applied.status, "changed")

            def undo_runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                calls.append(list(args))
                tags = APEv2(t1)
                tags["MP3GAIN_UNDO"] = "+002,+002,N"
                tags.save(t1)
                return 0, b"", b""

            undone = tg.undo_album_gain(
                album, which=lambda _: "/fake/mp3gain", run_mp3gain=undo_runner
            )
            self.assertEqual(undone.status, "undone")
            # Must use -g -3 (post -1 minus pre +2), NOT -u (which would wipe prior +2).
            self.assertEqual(calls[1], ["/fake/mp3gain", "-g", "-3", str(t1)])

    def test_lock_held_and_default_runner_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3")
            with self.assertRaises(tg.ak_album.LockHeldError):
                tg.apply_album_gain(
                    album,
                    [t1],
                    which=lambda _: "/fake/mp3gain",
                    run_mp3gain=lambda _a, _t: (0, b"", b""),
                    acquire_lock=lambda _p: None,
                )

        code, out, err = tg.default_run_mp3gain(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok')"],
            timeout_s=10.0,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, b"ok")
        self.assertEqual(err, b"")


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
