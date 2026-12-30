"""Unit and smoke tests for `th_integrity` (corrupt MP3 and fake-320 detection)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import th_integrity as ti  # noqa: E402 - import follows src bootstrap

#: Valid MPEG1 Layer3 silent frame: 128 kbps, 44.1 kHz, 417 bytes (~26.1 ms).
_FRAME_128_44K = b"\xff\xfb\x90\x00" + bytes(413)
#: Valid MPEG1 Layer3 silent frame: 320 kbps, 44.1 kHz, 1044 bytes (~26.1 ms).
_FRAME_320_44K = b"\xff\xfb\xe0\x00" + bytes(1040)
#: Valid MPEG1 Layer3 silent frame: 320 kbps, 32.0 kHz, 1440 bytes (~36.0 ms).
_FRAME_320_32K = b"\xff\xfb\xe8\x00" + bytes(1436)


def _write_frames(path: Path, frame: bytes, count: int = 10) -> Path:
    """Write *count* repeated MPEG frames to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * count)
    return path


def _sine_pcm(
    freqs_hz: Sequence[float],
    *,
    sample_rate: int = 44100,
    duration_s: float = 0.5,
    amplitude: float = 0.25,
) -> bytes:
    """Synthesize mono float32 little-endian PCM containing summed sine waves."""
    t = np.arange(int(sample_rate * duration_s), dtype=np.float64) / sample_rate
    signal = np.zeros_like(t)
    for freq in freqs_hz:
        signal += amplitude * np.sin(2.0 * np.pi * freq * t)
    return signal.astype("<f4").tobytes()


class TestWindowStartsAndCutoffMath(unittest.TestCase):
    """Pure math helpers for window scheduling and FFT cutoff analysis."""

    def test_window_starts_covers_durations(self) -> None:
        self.assertEqual(ti.compute_window_starts(0.0), [])
        self.assertEqual(ti.compute_window_starts(-1.0), [])
        self.assertEqual(ti.compute_window_starts(3.0), [0.0])
        self.assertEqual(ti.compute_window_starts(5.0), [0.0])
        # Single centered window for 5s < duration < 10s.
        starts_7 = ti.compute_window_starts(7.0)
        self.assertEqual(len(starts_7), 1)
        self.assertAlmostEqual(starts_7[0], 1.0, places=3)
        # Two evenly spaced windows for 12s.
        starts_12 = ti.compute_window_starts(12.0)
        self.assertEqual(len(starts_12), 2)
        # Three evenly spaced windows for a normal 180s track.
        starts_180 = ti.compute_window_starts(180.0)
        self.assertEqual(len(starts_180), 3)
        self.assertLess(starts_180[0], starts_180[1])
        self.assertLess(starts_180[1], starts_180[2])

    def test_analyze_pcm_cutoff_distinguishes_fullband_and_lowpass(self) -> None:
        full_pcm = np.frombuffer(
            _sine_pcm([10000.0, 12000.0, 18000.0, 19500.0]), dtype="<f4"
        )
        full_result = ti.analyze_pcm_cutoff(full_pcm, 44100, cutoff_hz=16500)
        self.assertIsNotNone(full_result)
        assert full_result is not None
        mid_db, high_db = full_result
        self.assertGreater(mid_db, ti.MIN_MID_BAND_DB)
        self.assertLess(mid_db - high_db, ti.DROP_THRESHOLD_DB)

        lowpass_pcm = np.frombuffer(_sine_pcm([10000.0, 12000.0]), dtype="<f4")
        lp_result = ti.analyze_pcm_cutoff(lowpass_pcm, 44100, cutoff_hz=16500)
        self.assertIsNotNone(lp_result)
        assert lp_result is not None
        lp_mid, lp_high = lp_result
        self.assertGreater(lp_mid, ti.MIN_MID_BAND_DB)
        self.assertGreaterEqual(lp_mid - lp_high, ti.DROP_THRESHOLD_DB)

    def test_analyze_pcm_cutoff_returns_none_for_short_or_out_of_range(self) -> None:
        short = np.zeros(100, dtype=np.float32)
        self.assertIsNone(ti.analyze_pcm_cutoff(short, 44100))
        # Cutoff above Nyquist leaves no high-band bins.
        normal = np.zeros(ti.FFT_SIZE * 2, dtype=np.float32)
        self.assertIsNone(ti.analyze_pcm_cutoff(normal, 44100, cutoff_hz=25000))


class TestCheckTrackIntegrity(unittest.TestCase):
    """Per-track corrupt and fake-320 detection with injected tool seams."""

    def test_fast_fail_on_missing_empty_and_unreadable_files(self) -> None:
        called = False

        def fail_if_called(
            args: Sequence[str], timeout_s: float
        ) -> tuple[int, bytes, bytes]:
            nonlocal called
            called = True
            return 0, b"", b""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.mp3"
            res_missing = ti.check_track_integrity(
                missing, which=lambda _: "/fake/ffmpeg", run_ffmpeg=fail_if_called
            )
            self.assertEqual(res_missing.status, "corrupt")
            self.assertEqual(res_missing.bitrate_kbps, 0)
            self.assertIsNotNone(res_missing.detail)

            empty = root / "empty.mp3"
            empty.write_bytes(b"")
            res_empty = ti.check_track_integrity(
                empty, which=lambda _: "/fake/ffmpeg", run_ffmpeg=fail_if_called
            )
            self.assertEqual(res_empty.status, "corrupt")
            self.assertIn("empty", res_empty.detail or "")

            garbage = root / "garbage.mp3"
            garbage.write_bytes(b"not an mp3 file at all" * 20)
            res_garbage = ti.check_track_integrity(
                garbage, which=lambda _: "/fake/ffmpeg", run_ffmpeg=fail_if_called
            )
            self.assertEqual(res_garbage.status, "corrupt")
            self.assertIn("unreadable", res_garbage.detail or "")
            self.assertFalse(called)

    def test_missing_ffmpeg_raises_missing_tool_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            track = _write_frames(Path(tmp) / "ok.mp3", _FRAME_128_44K)
            with self.assertRaises(ti.MissingToolError):
                ti.check_track_integrity(track, which=lambda _: None)

    def test_ffmpeg_decode_errors_and_timeouts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            track = _write_frames(Path(tmp) / "track.mp3", _FRAME_128_44K)

            # Non-zero exit with multi-line stderr -> first non-empty line recorded.
            res_err = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=lambda _a, _t: (
                    1,
                    b"",
                    b"\nHeader missing\nSecond line\n",
                ),
            )
            self.assertEqual(res_err.status, "corrupt")
            self.assertEqual(res_err.bitrate_kbps, 128)
            self.assertEqual(res_err.detail, "Header missing")

            # Non-zero exit with empty stderr.
            res_code = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=lambda _a, _t: (2, b"", b""),
            )
            self.assertEqual(res_code.status, "corrupt")
            self.assertIn("code 2", res_code.detail or "")

            # Zero exit with non-empty stderr still flags corrupt.
            res_stderr = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=lambda _a, _t: (0, b"", b"invalid frame sync\n"),
            )
            self.assertEqual(res_stderr.status, "corrupt")
            self.assertEqual(res_stderr.detail, "invalid frame sync")

            # Timeout during decode.
            def raise_timeout(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise subprocess.TimeoutExpired(list(args), timeout_s)

            res_to = ti.check_track_integrity(
                track,
                timeout_s=5.0,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=raise_timeout,
            )
            self.assertEqual(res_to.status, "error")
            self.assertIn("timed out", res_to.detail or "")

            # OSError during decode.
            def raise_oserror(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise OSError("exec failed")

            res_os = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=raise_oserror,
            )
            self.assertEqual(res_os.status, "error")
            self.assertIn("exec failed", res_os.detail or "")

    def test_low_bitrate_and_low_sample_rate_skip_fake_320_check(self) -> None:
        calls: list[list[str]] = []

        def ok_runner(
            args: Sequence[str], timeout_s: float
        ) -> tuple[int, bytes, bytes]:
            calls.append(list(args))
            return 0, b"", b""

        with tempfile.TemporaryDirectory() as tmp:
            low_br = _write_frames(Path(tmp) / "low.mp3", _FRAME_128_44K)
            res_low = ti.check_track_integrity(
                low_br, which=lambda _: "/fake/ffmpeg", run_ffmpeg=ok_runner
            )
            self.assertEqual(res_low.status, "ok")
            self.assertEqual(res_low.bitrate_kbps, 128)
            self.assertEqual(len(calls), 1)

            calls.clear()
            low_sr = _write_frames(Path(tmp) / "low_sr.mp3", _FRAME_320_32K)
            res_sr = ti.check_track_integrity(
                low_sr, which=lambda _: "/fake/ffmpeg", run_ffmpeg=ok_runner
            )
            self.assertEqual(res_sr.status, "ok")
            self.assertEqual(res_sr.bitrate_kbps, 320)
            self.assertEqual(len(calls), 1)

    def test_high_bitrate_fake_320_vs_clean_vs_silent_vs_extract_failure(self) -> None:
        full_pcm = _sine_pcm([10000.0, 12000.0, 18000.0, 19500.0])
        lowpass_pcm = _sine_pcm([10000.0, 12000.0])
        silent_pcm = np.zeros(44100 // 2, dtype="<f4").tobytes()

        with tempfile.TemporaryDirectory() as tmp:
            track = _write_frames(Path(tmp) / "hi.mp3", _FRAME_320_44K, count=400)

            def make_runner(
                pcm_bytes: bytes, *, fail_pcm: bool = False, timeout_pcm: bool = False
            ) -> ti.RunFfmpegFn:
                def _run(
                    args: Sequence[str], timeout_s: float
                ) -> tuple[int, bytes, bytes]:
                    if "null" in args:
                        return 0, b"", b""
                    if timeout_pcm:
                        raise subprocess.TimeoutExpired(list(args), timeout_s)
                    if fail_pcm:
                        return 1, b"", b"extract error"
                    return 0, pcm_bytes, b""

                return _run

            res_clean = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(full_pcm),
            )
            self.assertEqual(res_clean.status, "ok")
            self.assertEqual(res_clean.bitrate_kbps, 320)
            self.assertIsNone(res_clean.detail)

            res_fake = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(lowpass_pcm),
            )
            self.assertEqual(res_fake.status, "suspected_fake_320")
            self.assertIn("spectral drop", res_fake.detail or "")

            res_silent = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(silent_pcm),
            )
            self.assertEqual(res_silent.status, "ok")

            res_fail = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(b"", fail_pcm=True),
            )
            self.assertEqual(res_fail.status, "error")

            res_timeout = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(b"", timeout_pcm=True),
            )
            self.assertEqual(res_timeout.status, "error")

            # Short PCM (too small for FFT) yields ok cleanly.
            res_short = ti.check_track_integrity(
                track,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(b"\x00" * 16),
            )
            self.assertEqual(res_short.status, "ok")

            # Cutoff above Nyquist (analyze_pcm_cutoff returns None) yields ok cleanly.
            res_nyq = ti.check_track_integrity(
                track,
                cutoff_hz=25000,
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=make_runner(lowpass_pcm),
            )
            self.assertEqual(res_nyq.status, "ok")

    def test_linear_power_averaging_avoids_quiet_window_false_positive(self) -> None:
        # Window 1 is full-band audio; windows 2 and 3 have active mid-band energy
        # with no high-band content (e.g. quiet vocal/bass bridge).
        # dB-domain averaging would average (-40, -120, -120) -> -93 dB and false-positive;
        # linear-power averaging preserves the full-band high energy from window 1.
        full_pcm = _sine_pcm([10000.0, 12000.0, 18000.0, 19500.0], amplitude=0.25)
        quiet_bridge = _sine_pcm([10000.0, 12000.0], amplitude=0.05)
        windows = [full_pcm, quiet_bridge, quiet_bridge]
        idx = 0

        def mixed_runner(
            args: Sequence[str], _timeout_s: float
        ) -> tuple[int, bytes, bytes]:
            nonlocal idx
            if "null" in args:
                return 0, b"", b""
            pcm = windows[min(idx, len(windows) - 1)]
            idx += 1
            return 0, pcm, b""

        with tempfile.TemporaryDirectory() as tmp:
            # 600 frames (~15.7s) -> 3 windows.
            track = _write_frames(Path(tmp) / "mixed.mp3", _FRAME_320_44K, count=600)
            res = ti.check_track_integrity(
                track, which=lambda _: "/fake/ffmpeg", run_ffmpeg=mixed_runner
            )
            self.assertEqual(res.status, "ok")

    def test_check_tracks_integrity_batch(self) -> None:
        self.assertEqual(
            ti.check_tracks_integrity([], which=lambda _: "/fake/ffmpeg"), ()
        )
        with self.assertRaises(ti.MissingToolError):
            ti.check_tracks_integrity([Path("a.mp3")], which=lambda _: None)

        with tempfile.TemporaryDirectory() as tmp:
            t1 = _write_frames(Path(tmp) / "a.mp3", _FRAME_128_44K)
            t2 = Path(tmp) / "empty.mp3"
            t2.write_bytes(b"")
            results = ti.check_tracks_integrity(
                [t1, t2],
                which=lambda _: "/fake/ffmpeg",
                run_ffmpeg=lambda _a, _t: (0, b"", b""),
            )
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0].status, "ok")
            self.assertEqual(results[1].status, "corrupt")

    def test_default_subprocess_runner_smoke(self) -> None:
        code, out, err = ti.default_run_ffmpeg(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'hi')"],
            timeout_s=10.0,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, b"hi")
        self.assertEqual(err, b"")

        if (
            os.environ.get("TAGSMITH_OFFLINE") != "1"
            and shutil.which("ffmpeg") is not None
        ):  # pragma: no branch - host- and env-dependent smoke check
            with tempfile.TemporaryDirectory() as tmp:
                track = _write_frames(Path(tmp) / "real.mp3", _FRAME_128_44K, count=5)
                res = ti.check_track_integrity(track)
                self.assertIn(res.status, ("ok", "corrupt"))


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
