"""Unit tests for `th_duplicates` (report-only duplicate detection)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from mutagen.id3 import ID3, TIT2, TPE1

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import th_duplicates as td  # noqa: E402 - import follows src bootstrap

#: Valid MPEG1 Layer3 silent frame: 128 kbps, 44.1 kHz, 417 bytes (~26.12 ms).
_FRAME_128_44K = b"\xff\xfb\x90\x00" + bytes(413)


def _write_tagged_mp3(
    path: Path,
    artist: str | None,
    title: str | None,
    *,
    frames: int = 100,
) -> Path:
    """Create a synthetic MP3 with optional TPE1/TIT2 frames and ~*frames* MPEG frames."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME_128_44K * frames)
    if artist is not None or title is not None:
        id3 = ID3()
        if artist is not None:
            id3.add(TPE1(encoding=3, text=[artist]))
        if title is not None:
            id3.add(TIT2(encoding=3, text=[title]))
        id3.save(path, v2_version=4)
    return path


def _chirp_pcm(
    start_hz: float,
    end_hz: float,
    *,
    sample_rate: int = 8000,
    duration_s: float = 1.5,
    offset_samples: int = 0,
) -> bytes:
    """Generate a frequency-modulated float32 PCM test signal."""
    n = int(sample_rate * duration_s)
    t = (np.arange(n, dtype=np.float64) + offset_samples) / sample_rate
    phase = (
        2.0 * np.pi * (start_hz * t + 0.5 * (end_hz - start_hz) * (t**2) / duration_s)
    )
    signal = 0.5 * np.sin(phase)
    return signal.astype("<f4").tobytes()


class TestNormalizationAndMath(unittest.TestCase):
    """Tag normalization, Chromaprint comparison, and spectral correlation."""

    def test_normalize_tag_text_strips_noise_and_punctuation(self) -> None:
        self.assertEqual(
            td.normalize_tag_text("Yesterday (Remastered)"),
            "yesterday",
        )
        self.assertEqual(
            td.normalize_tag_text("Yesterday (2009 Remaster)"),
            "yesterday",
        )
        self.assertEqual(
            td.normalize_tag_text("Hello, World! [Bonus Track]"),
            "hello world",
        )
        self.assertEqual(
            td.normalize_tag_text("  The   Song - (Deluxe Edition)  "),
            "the song",
        )
        # Meaningful parentheticals remain intact (punctuation stripped).
        self.assertEqual(
            td.normalize_tag_text("(Don't Fear) The Reaper"),
            "dont fear the reaper",
        )
        # If the entire string is noise, fallback preserves normalized words.
        self.assertEqual(
            td.normalize_tag_text("(Bonus Track)"),
            "bonus track",
        )
        self.assertEqual(td.normalize_tag_text("   "), "")

    def test_chromaprint_similarity(self) -> None:
        fp_a = [0x12345678 + i * 997 for i in range(40)]
        fp_shifted = [0] * 3 + fp_a[:-3]
        fp_diff = [v ^ 0xFFFFFFFF for v in fp_a]
        self.assertAlmostEqual(td.chromaprint_similarity(fp_a, fp_a), 1.0, places=5)
        self.assertGreaterEqual(td.chromaprint_similarity(fp_a, fp_shifted), 0.99)
        self.assertLess(td.chromaprint_similarity(fp_a, fp_diff), 0.6)
        self.assertEqual(td.chromaprint_similarity([0x00000000], [0xFFFFFFFF]), 0.0)
        self.assertEqual(td.chromaprint_similarity([], fp_a), 0.0)
        # Edge-only 1-element coincidence at a large lag must not score 1.0.
        fp_edge_a = [0x00000000] * 15 + [0x12345678]
        fp_edge_b = [0x12345678] + [0xFFFFFFFF] * 15
        self.assertLess(td.chromaprint_similarity(fp_edge_a, fp_edge_b), 0.5)

    def test_spectral_similarity(self) -> None:
        sig_a = np.frombuffer(_chirp_pcm(300.0, 2800.0), dtype="<f4")
        sig_a_shifted = np.frombuffer(
            _chirp_pcm(300.0, 2800.0, offset_samples=600), dtype="<f4"
        )
        sig_b = np.frombuffer(_chirp_pcm(3200.0, 400.0), dtype="<f4")
        short_3frames = np.frombuffer(
            _chirp_pcm(300.0, 2800.0, duration_s=0.15), dtype="<f4"
        )
        silent = np.zeros(8000, dtype=np.float32)
        too_short = np.zeros(100, dtype=np.float32)

        self.assertGreaterEqual(td.spectral_similarity(sig_a, sig_a), 0.99)
        self.assertGreaterEqual(td.spectral_similarity(sig_a, sig_a_shifted), 0.85)
        self.assertGreaterEqual(
            td.spectral_similarity(short_3frames, short_3frames), 0.99
        )
        self.assertLess(td.spectral_similarity(sig_a, sig_b), 0.5)
        self.assertEqual(td.spectral_similarity(silent, sig_a), 0.0)
        self.assertEqual(td.spectral_similarity(too_short, sig_a), 0.0)
        # A 2.0-second offset (~62 frames at 8 kHz / hop 256) is within the 3.0s
        # duration tolerance and must still align under the expanded spectral lag.
        long_a = np.frombuffer(_chirp_pcm(300.0, 2800.0, duration_s=8.0), dtype="<f4")
        long_shifted = np.frombuffer(
            _chirp_pcm(300.0, 2800.0, duration_s=8.0, offset_samples=16000),
            dtype="<f4",
        )
        self.assertGreaterEqual(td.spectral_similarity(long_a, long_shifted), 0.85)


class TestDetectDuplicates(unittest.TestCase):
    """End-to-end duplicate grouping, album overlap, and confirmation seams."""

    def test_empty_and_no_candidates_skips_external_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            alb = Path(tmp) / "Alb1"
            t1 = _write_tagged_mp3(alb / "01.mp3", "Artist A", "Song One", frames=100)
            t2 = _write_tagged_mp3(alb / "02.mp3", "Artist A", "Song Two", frames=100)
            # Same title/artist but > 3.0s duration difference (100 vs 300 frames ~ 5.2s diff).
            t3 = _write_tagged_mp3(alb / "03.mp3", "Artist A", "Song One", frames=300)
            # Missing title -> skipped from candidate grouping.
            t4 = _write_tagged_mp3(alb / "04.mp3", "Artist A", None, frames=100)
            # Completely untagged MP3 (tags is None) -> skipped cleanly.
            t5 = _write_tagged_mp3(alb / "05.mp3", None, None, frames=100)
            # Unreadable file -> recorded in skipped_unreadable.
            bad = alb / "06.mp3"
            bad.write_bytes(b"corrupt")

            report = td.detect_duplicates(
                [
                    (alb, t1),
                    (alb, t1),
                    (alb, t2),
                    (alb, t3),
                    (alb, t4),
                    (alb, t5),
                    (alb, bad),
                ],
                which=lambda _: None,
            )
            self.assertEqual(report.groups, ())
            self.assertEqual(report.album_pairs, ())
            self.assertEqual(report.skipped_unreadable, (bad,))

    def test_fpcalc_confirmation_confirmed_and_tag_only_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a1 = Path(tmp) / "Album1"
            a2 = Path(tmp) / "Album2"
            t1 = _write_tagged_mp3(a1 / "01.mp3", "Band", "Track (Remastered)")
            t2 = _write_tagged_mp3(a2 / "01.mp3", "Band", "Track")

            fp_same = ",".join(str(1000 + i * 17) for i in range(32))
            fp_other = ",".join(str((1000 + i * 17) ^ 0x7FFFFFFF) for i in range(32))

            def fpcalc_same(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                return 0, f"DURATION=120\nFINGERPRINT={fp_same}\n".encode(), b""

            rep_same = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/fpcalc" if name == "fpcalc" else None,
                run_command=fpcalc_same,
            )
            self.assertEqual(len(rep_same.groups), 1)
            self.assertEqual(rep_same.groups[0].match_kind, "confirmed_audio")
            self.assertEqual(rep_same.groups[0].method, "fpcalc")
            self.assertGreaterEqual(rep_same.groups[0].similarity, 0.85)
            self.assertEqual(len(rep_same.album_pairs), 1)
            self.assertAlmostEqual(rep_same.album_pairs[0].overlap_ratio, 1.0)

            def fpcalc_diff(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                fp = fp_same if str(t1) in args else fp_other
                return 0, f"FINGERPRINT={fp}\n".encode(), b""

            rep_diff = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/fpcalc" if name == "fpcalc" else None,
                run_command=fpcalc_diff,
            )
            self.assertEqual(rep_diff.groups[0].match_kind, "tag_only")
            self.assertEqual(rep_diff.groups[0].method, "fpcalc")
            # Unconfirmed tag_only clusters must NOT produce duplicate album pairs.
            self.assertEqual(rep_diff.album_pairs, ())

            # Failed / bad / empty / missing-key fpcalc output degrades cleanly to tag_only.
            def _make_const(res: tuple[int, bytes, bytes]) -> td.RunCommandFn:
                def _run(
                    _args: Sequence[str], _timeout: float
                ) -> tuple[int, bytes, bytes]:
                    return res

                return _run

            for fake_res in (
                (0, b"FINGERPRINT=not_an_int\n", b""),
                (1, b"", b"fpcalc error"),
                (0, b"FINGERPRINT=\n", b""),
                (0, b"DURATION=120\n", b""),
            ):
                rep_bad_fp = td.detect_duplicates(
                    [(a1, t1), (a2, t2)],
                    which=lambda name: "/fake/fpcalc" if name == "fpcalc" else None,
                    run_command=_make_const(fake_res),
                )
                self.assertEqual(rep_bad_fp.groups[0].match_kind, "tag_only")

            def raise_timeout(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise subprocess.TimeoutExpired(list(args), timeout_s)

            rep_to = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/fpcalc" if name == "fpcalc" else None,
                run_command=raise_timeout,
            )
            self.assertEqual(rep_to.groups[0].match_kind, "tag_only")

    def test_spectral_fallback_confirmed_tag_only_missing_tool_and_readonly(
        self,
    ) -> None:
        pcm_a = _chirp_pcm(300.0, 2800.0)
        pcm_b = _chirp_pcm(3200.0, 400.0)

        with tempfile.TemporaryDirectory() as tmp:
            a1 = Path(tmp) / "Album1"
            a2 = Path(tmp) / "Album2"
            t1 = _write_tagged_mp3(a1 / "01.mp3", "Band", "Hit Song")
            t2 = _write_tagged_mp3(a2 / "01.mp3", "Band", "Hit Song [Bonus Track]")

            before_hashes = {
                p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (t1, t2)
            }

            # Missing both fpcalc and ffmpeg raises MissingToolError.
            with self.assertRaises(td.MissingToolError):
                td.detect_duplicates([(a1, t1), (a2, t2)], which=lambda _: None)

            # Matching spectral windows -> confirmed_audio.
            rep_match = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=lambda _a, _t: (0, pcm_a, b""),
            )
            self.assertEqual(len(rep_match.groups), 1)
            self.assertEqual(rep_match.groups[0].match_kind, "confirmed_audio")
            self.assertEqual(rep_match.groups[0].method, "spectral")

            # Distinct spectral windows -> tag_only.
            def diff_ffmpeg(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                return 0, pcm_a if str(t1) in args else pcm_b, b""

            rep_diff = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=diff_ffmpeg,
            )
            self.assertEqual(rep_diff.groups[0].match_kind, "tag_only")
            self.assertEqual(rep_diff.groups[0].method, "spectral")

            # ffmpeg error / timeout -> tag_only cleanly.
            rep_err = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=lambda _a, _t: (1, b"", b"decode error"),
            )
            self.assertEqual(rep_err.groups[0].match_kind, "tag_only")

            def raise_timeout(
                args: Sequence[str], timeout_s: float
            ) -> tuple[int, bytes, bytes]:
                raise subprocess.TimeoutExpired(list(args), timeout_s)

            rep_to = td.detect_duplicates(
                [(a1, t1), (a2, t2)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=raise_timeout,
            )
            self.assertEqual(rep_to.groups[0].match_kind, "tag_only")

            # Verify strict read-only invariant.
            after_hashes = {
                p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (t1, t2)
            }
            self.assertEqual(before_hashes, after_hashes)

    def test_album_level_80_percent_threshold(self) -> None:
        pcm = _chirp_pcm(300.0, 2800.0)
        with tempfile.TemporaryDirectory() as tmp:
            alb_a = Path(tmp) / "AlbA"
            alb_b = Path(tmp) / "AlbB"
            alb_c = Path(tmp) / "AlbC"
            tracks: list[tuple[Path, Path]] = []
            # AlbA has 5 tracks; AlbB shares 4 of them (80% -> flagged);
            # AlbC shares 3 of them (60% -> not flagged).
            for idx in range(1, 6):
                p_a = _write_tagged_mp3(alb_a / f"0{idx}.mp3", "Art", f"Song {idx}")
                tracks.append((alb_a, p_a))
                if idx <= 4:
                    p_b = _write_tagged_mp3(alb_b / f"0{idx}.mp3", "Art", f"Song {idx}")
                else:
                    p_b = _write_tagged_mp3(alb_b / f"0{idx}.mp3", "Art", "Unique B")
                tracks.append((alb_b, p_b))
                if idx <= 3:
                    p_c = _write_tagged_mp3(alb_c / f"0{idx}.mp3", "Art", f"Song {idx}")
                else:
                    p_c = _write_tagged_mp3(
                        alb_c / f"0{idx}.mp3", "Art", f"Unique C {idx}"
                    )
                tracks.append((alb_c, p_c))

            report = td.detect_duplicates(
                tracks,
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=lambda _a, _t: (0, pcm, b""),
            )
            pair_keys = {(p.album_a, p.album_b) for p in report.album_pairs}
            self.assertIn((alb_a, alb_b), pair_keys)
            self.assertNotIn((alb_a, alb_c), pair_keys)
            self.assertNotIn((alb_b, alb_c), pair_keys)

    def test_same_album_duplicates_reverse_order_and_multi_duration_clusters(
        self,
    ) -> None:
        pcm = _chirp_pcm(300.0, 2800.0)
        with tempfile.TemporaryDirectory() as tmp:
            alb_z = Path(tmp) / "AlbZ"
            alb_a = Path(tmp) / "AlbA"
            # Two short duplicates (100 frames) in AlbZ + AlbA (AlbZ shorter so
            # str(track_a.album_dir) > str(track_b.album_dir)), plus a second copy
            # inside AlbZ, plus a much longer version (350 frames) in AlbA.
            z1 = _write_tagged_mp3(alb_z / "01.mp3", "Band", "Echo", frames=100)
            z2 = _write_tagged_mp3(alb_z / "02.mp3", "Band", "Echo", frames=102)
            a1 = _write_tagged_mp3(alb_a / "01.mp3", "Band", "Echo", frames=105)
            a_long = _write_tagged_mp3(alb_a / "02.mp3", "Band", "Echo", frames=350)

            report = td.detect_duplicates(
                [(alb_z, z1), (alb_z, z2), (alb_a, a1), (alb_a, a_long)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=lambda _a, _t: (0, pcm, b""),
            )
            # Only the 3 short tracks form a cluster; the 350-frame outlier stays solo.
            self.assertEqual(len(report.groups), 1)
            self.assertEqual(len(report.groups[0].tracks), 3)
            # Same-album pair (z1, z2) does not produce a self album-pair.
            for pair in report.album_pairs:
                self.assertNotEqual(pair.album_a, pair.album_b)

    def test_three_track_cluster_does_not_taint_unrelated_track(self) -> None:
        pcm_same = _chirp_pcm(300.0, 2800.0)
        pcm_diff = _chirp_pcm(3200.0, 400.0)
        with tempfile.TemporaryDirectory() as tmp:
            a1 = Path(tmp) / "Alb1"
            a2 = Path(tmp) / "Alb2"
            a3 = Path(tmp) / "Alb3"
            t1 = _write_tagged_mp3(a1 / "01.mp3", "Band", "Same Name")
            t2 = _write_tagged_mp3(a2 / "01.mp3", "Band", "Same Name")
            t3 = _write_tagged_mp3(a3 / "01.mp3", "Band", "Same Name")
            t4 = _write_tagged_mp3(a3 / "02.mp3", "Band", "Same Name")

            def runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                if str(t1) in args or str(t2) in args:
                    return 0, pcm_same, b""
                return 0, pcm_diff, b""

            # 3-track cluster: t1 & t2 match, t3 is unrelated -> t3 excluded.
            rep3 = td.detect_duplicates(
                [(a1, t1), (a2, t2), (a3, t3)],
                which=lambda name: "/fake/ffmpeg" if name == "ffmpeg" else None,
                run_command=runner,
            )
            self.assertEqual(len(rep3.groups), 1)
            self.assertEqual(rep3.groups[0].match_kind, "confirmed_audio")
            self.assertEqual([t.path for t in rep3.groups[0].tracks], [t1, t2])
            self.assertEqual(
                {(p.album_a, p.album_b) for p in rep3.album_pairs}, {(a1, a2)}
            )

            # 4-track cluster: t1 & t2 match; t3 & t4 have different audio from t1/t2
            # and from each other (using fpcalc with 3 distinct fingerprints).
            fp1 = ",".join(str(1000 + i * 17) for i in range(32))
            fp3 = ",".join(str((1000 + i * 17) ^ 0xAAAAAAAA) for i in range(32))
            fp4 = ",".join(str((1000 + i * 17) ^ 0x55555555) for i in range(32))

            def fp_runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                if str(t3) in args:
                    return 0, f"FINGERPRINT={fp3}\n".encode(), b""
                if str(t4) in args:
                    return 0, f"FINGERPRINT={fp4}\n".encode(), b""
                return 0, f"FINGERPRINT={fp1}\n".encode(), b""

            rep4 = td.detect_duplicates(
                [(a1, t1), (a2, t2), (a3, t3), (a3, t4)],
                which=lambda name: "/fake/fpcalc" if name == "fpcalc" else None,
                run_command=fp_runner,
            )
            by_kind = {g.match_kind: g for g in rep4.groups}
            self.assertEqual(set(by_kind), {"confirmed_audio", "tag_only"})
            self.assertEqual(
                [t.path for t in by_kind["confirmed_audio"].tracks], [t1, t2]
            )
            self.assertEqual([t.path for t in by_kind["tag_only"].tracks], [t3, t4])

    def test_default_run_command_smoke(self) -> None:
        code, out, err = td.default_run_command(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok')"],
            timeout_s=10.0,
        )
        self.assertEqual(code, 0)
        self.assertEqual(out, b"ok")
        self.assertEqual(err, b"")


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
