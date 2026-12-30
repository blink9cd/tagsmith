"""CLI tests for `health.py` (flags, counts lines, JSON, changed-list, exit codes)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

import numpy as np
from mutagen.id3 import ID3, TCON, TIT2, TPE1

_HERE = Path(__file__).resolve().parent
_TOOL = _HERE.parent
if str(_TOOL) not in sys.path:
    sys.path.insert(0, str(_TOOL))

import health  # noqa: E402 - import follows tool root bootstrap

#: Minimal valid MPEG1 Layer3 silent frame: 128 kbps, 44.1 kHz (417 bytes).
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Minimal valid MPEG1 Layer3 silent frame: 320 kbps, 44.1 kHz (1044 bytes).
_FRAME_320 = b"\xff\xfb\xe0\x00" + bytes(1040)


def _write_track(
    path: Path,
    artist: str,
    title: str,
    genre: str,
    *,
    frame: bytes = _FRAME,
    count: int = 4,
) -> Path:
    """Write a minimal MP3 with TPE1, TIT2, and TCON frames."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * count)
    tags = ID3()
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TCON(encoding=3, text=[genre]))
    tags.save(path, v2_version=4)
    return path


def _fake_runner(args: Sequence[str], timeout_s: float) -> tuple[int, bytes, bytes]:
    """Fake external tool runner returning clean zero exit."""
    return 0, b"", b""


class TestHealthCli(unittest.TestCase):
    """End-to-end CLI behavior for `health.py`."""

    def _wiring(
        self,
        *,
        which: health.th_gain.WhichFn | None = None,
        run_command: health.RunCommandFn | None = None,
        acquire_lock: health.ak_album.AcquireLock | None = None,
    ) -> health.Wiring:
        return health.Wiring(
            which=which or (lambda name: f"/fake/{name}"),
            run_command=run_command or _fake_runner,
            acquire_lock=acquire_lock or health.ak_album.acquire_album_lock,
            environ={},
        )

    def _run(
        self, argv: Sequence[str], *, wiring: health.Wiring | None = None
    ) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = health.main(argv, wiring=wiring or self._wiring(), prog="health")
        return code, out.getvalue(), err.getvalue()

    def test_help_and_real_wiring(self) -> None:
        help_out = io.StringIO()
        with contextlib.redirect_stdout(help_out), self.assertRaises(SystemExit):
            health.main(["--help"], prog="health")
        self.assertIn("--mode", help_out.getvalue())
        self.assertIn("default: scan", help_out.getvalue())

        rw = health.real_wiring()
        self.assertIsNotNone(rw.which)
        self.assertIsNotNone(rw.run_command)

    def test_scan_album_and_library_counts_lines_and_all_report_branches(self) -> None:
        t_axis = np.arange(44100 // 2, dtype=np.float64) / 44100
        lowpass_pcm = (
            (0.25 * np.sin(2.0 * np.pi * 10000.0 * t_axis)).astype("<f4").tobytes()
        )

        def mixed_runner(
            args: Sequence[str], timeout_s: float
        ) -> tuple[int, bytes, bytes]:
            if args[0].endswith("fpcalc"):
                return 0, b"DURATION=10\nFINGERPRINT=1,2,3,4\n", b""
            if "pipe:1" in args:
                return 0, lowpass_pcm, b""
            return 0, b"", b""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            alb1 = lib / "Band" / "Album 1"
            alb2 = lib / "Band" / "Album 2"
            _write_track(
                alb1 / "01.mp3", "Band", "Song", "Punk-Pop", frame=_FRAME_320, count=200
            )
            _write_track(
                alb2 / "01.mp3", "Band", "Song", "Pop Punk", frame=_FRAME_320, count=200
            )
            (alb2 / "02_empty.mp3").write_bytes(b"")

            rules_path = root / "rules.toml"
            rules_path.write_bytes(
                (
                    'schema = 1\n\n[genres]\ncanonical = ["Pop Punk"]\n\n'
                    '[genres.map]\n"Punk-Pop" = "Pop Punk"\n'
                ).encode("utf-8")
            )

            # Album scan with --progress-lines appends undo tags/art suffix.
            code, out, _ = self._run(
                [
                    "--album",
                    str(alb1),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules_path),
                    "--progress-lines",
                ],
                wiring=self._wiring(run_command=mixed_runner),
            )
            self.assertEqual(code, 0)
            self.assertIn(
                "albums 1 · corrupt 0 · fake320 1 · gain 1 · duplicates 0 · genres 1 · unmapped 1 · errors 0"
                " · undo tags 0 · undo art 0",
                out.strip().splitlines()[-1],
            )

            # Library scan in text mode exercises corrupt, fake320, duplicates, album_pairs,
            # near-duplicates, non-canonical, and scan errors (empty MP3 -> exit 1).
            code_l, out_l, _ = self._run(
                [
                    "--library",
                    str(lib),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules_path),
                ],
                wiring=self._wiring(run_command=mixed_runner),
            )
            self.assertEqual(code_l, 1)
            self.assertIn("integrity [corrupt]", out_l)
            self.assertIn("integrity [suspected_fake_320]", out_l)
            self.assertIn("duplicate [confirmed_audio", out_l)
            self.assertIn("duplicate-album", out_l)
            self.assertIn("genre-near-duplicate", out_l)

            # Library scan with --json.
            code_j, out_j, _ = self._run(
                [
                    "--library",
                    str(lib),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules_path),
                    "--json",
                ],
                wiring=self._wiring(run_command=mixed_runner),
            )
            self.assertEqual(code_j, 1)
            doc = json.loads(out_j)
            self.assertEqual(doc["counts"]["albums"], 2)
            self.assertEqual(doc["counts"]["corrupt"], 1)
            self.assertEqual(doc["counts"]["fake320"], 2)
            self.assertEqual(doc["counts"]["duplicates"], 1)

            # Subset checks (no duplicates, no genres) in JSON and text.
            code_sub, out_sub, _ = self._run(
                [
                    "--album",
                    str(alb1),
                    "--mode",
                    "scan",
                    "--check",
                    "gain",
                    "--json",
                ]
            )
            self.assertEqual(code_sub, 0)
            sub_doc = json.loads(out_sub)
            self.assertIsNone(sub_doc["duplicates"])
            self.assertIsNone(sub_doc["genres"])

            # Subset scan without gain (genres only) in text mode.
            code_g, out_g, _ = self._run(
                [
                    "--album",
                    str(alb1),
                    "--mode",
                    "scan",
                    "--check",
                    "genres",
                    "--rules",
                    str(rules_path),
                ]
            )
            self.assertEqual(code_g, 0)
            self.assertIn("genres 1 · unmapped 1", out_g.strip().splitlines()[-1])

    def test_apply_and_undo_gain_and_genres_with_changed_list_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            alb = root / "Band" / "Album"
            t1 = _write_track(alb / "01.mp3", "Band", "Song", "Punk-Pop")
            orig = t1.read_bytes()
            rules_path = root / "rules.toml"
            rules_path.write_bytes(
                (
                    'schema = 1\n\n[genres]\ncanonical = ["Pop Punk"]\n\n'
                    '[genres.map]\n"Punk-Pop" = "Pop Punk"\n'
                ).encode("utf-8")
            )
            changed_list = root / "changed.txt"

            # Apply default writable checks (gain, genres) with --changed-list.
            code_a, out_a, _ = self._run(
                [
                    "--album",
                    str(alb),
                    "--mode",
                    "apply",
                    "--rules",
                    str(rules_path),
                    "--changed-list",
                    str(changed_list),
                    "--progress-lines",
                ]
            )
            self.assertEqual(code_a, 0)
            self.assertIn(
                "changed 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 0",
                out_a.strip().splitlines()[-1],
            )
            self.assertIn(str(t1), changed_list.read_text(encoding="utf-8"))

            # Undo gain + genres with --json (deduplicated to 1 track).
            code_u, out_u, _ = self._run(
                [
                    "--album",
                    str(alb),
                    "--mode",
                    "undo",
                    "--check",
                    "gain,genres",
                    "--check",
                    "gain",
                    "--json",
                ]
            )
            self.assertEqual(code_u, 0)
            u_doc = json.loads(out_u)
            self.assertEqual(u_doc["counts"]["undone"], 1)
            self.assertEqual(t1.read_bytes(), orig)

            # Second undo (nothing pending) -> unchanged in text mode.
            code_u2, out_u2, _ = self._run(
                ["--album", str(alb), "--mode", "undo", "--check", "gain"]
            )
            self.assertEqual(code_u2, 0)
            self.assertEqual(
                out_u2.strip().splitlines()[-1], "undone 0 · unchanged 1 · errors 0"
            )

            # Gain apply failure -> exit 1 with error line.
            code_err, out_err, _ = self._run(
                ["--album", str(alb), "--mode", "apply", "--check", "gain"],
                wiring=self._wiring(run_command=lambda _a, _t: (1, b"", b"fail\n")),
            )
            self.assertEqual(code_err, 1)
            self.assertIn("gain [error]", out_err)

            # --changed-list pointing at a directory triggers list write error -> exit 1.
            bad_list = root / "is_a_dir"
            bad_list.mkdir()
            code_bl, out_bl, _ = self._run(
                [
                    "--album",
                    str(alb),
                    "--mode",
                    "apply",
                    "--check",
                    "genres",
                    "--rules",
                    str(rules_path),
                    "--changed-list",
                    str(bad_list),
                ]
            )
            self.assertEqual(code_bl, 3)
            self.assertIn("error:", out_bl)

    def test_error_exit_codes_and_walk_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            alb = root / "Band" / "Album"
            _write_track(alb / "01.mp3", "Band", "Song", "Rock")

            # Missing external tool -> exit 2.
            code_missing, _, err_m = self._run(
                ["--album", str(alb), "--mode", "scan", "--check", "integrity"],
                wiring=self._wiring(which=lambda _: None),
            )
            self.assertEqual(code_missing, health.EXIT_CANNOT_RUN)
            self.assertIn("ffmpeg", err_m)

            # Lock held -> exit 2.
            code_lock, _, _ = self._run(
                ["--album", str(alb), "--mode", "apply", "--check", "gain"],
                wiring=self._wiring(acquire_lock=lambda _p: None),
            )
            self.assertEqual(code_lock, health.EXIT_CANNOT_RUN)

            # KeyboardInterrupt -> exit 130.
            with mock.patch.object(health, "_run_scan", side_effect=KeyboardInterrupt):
                code_int, _, err_i = self._run(["--album", str(alb), "--mode", "scan"])
            self.assertEqual(code_int, health.EXIT_INTERRUPTED)
            self.assertIn("interrupted", err_i)

            # ReportNotWrittenError -> exit 4.
            with mock.patch.object(
                health,
                "_write_stdout",
                side_effect=OSError("broken pipe"),
            ):
                code_rp, _, _ = self._run(["--album", str(alb), "--mode", "scan"])
            self.assertEqual(code_rp, health.ak_exit.EXIT_RECORD_NOT_WRITTEN)

            # _collect_album_tracks catches OSError on walk_album.
            with mock.patch.object(
                health.ak_album, "walk_album", side_effect=OSError("no access")
            ):
                collected, errs = health._collect_album_tracks([alb])
            self.assertEqual(collected, [])
            self.assertEqual(len(errs), 1)

            # Report formatting edge cases: ScanSummary.has_errors via errors/gain/genres
            # and format_action_text with genre errors.
            s_err = health.th_report.ScanSummary(
                target=alb, checks=(), album_count=0, errors=("bad",)
            )
            self.assertTrue(s_err.has_errors)
            self.assertIn("error: bad", health.th_report.format_scan_text(s_err))

            s_gain_err = health.th_report.ScanSummary(
                target=alb,
                checks=("gain",),
                album_count=2,
                gain=(
                    health.th_gain.AlbumGainScan(alb, "ok", 1),
                    health.th_gain.AlbumGainScan(alb, "error", 1, detail="boom"),
                ),
            )
            self.assertTrue(s_gain_err.has_errors)
            self.assertIn("gain [error]", health.th_report.format_scan_text(s_gain_err))

            s_genre_err = health.th_report.ScanSummary(
                target=alb,
                checks=("genres",),
                album_count=1,
                genres=health.th_genres.GenreScanReport(
                    counts=(),
                    near_duplicates=(),
                    non_canonical=(),
                    mappable_tracks=0,
                    errors=((alb / "x.mp3", "bad"),),
                ),
            )
            self.assertTrue(s_genre_err.has_errors)

            act_err = health.th_report.ActionSummary(
                mode="apply",
                target=alb,
                checks=("genres",),
                dry_run=False,
                changed_count=0,
                unchanged_count=1,
                error_count=1,
                genre_actions=(
                    health.th_genres.AlbumGenreAction(
                        album=alb, status="unchanged", unchanged_count=1
                    ),
                    health.th_genres.AlbumGenreAction(
                        album=alb, status="error", errors=(("01.mp3", "boom"),)
                    ),
                ),
            )
            self.assertIn(
                "genres [error]", health.th_report.format_action_text(act_err)
            )

    def test_invalid_flag_combinations_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            alb = Path(tmp).resolve()
            bad_cases = [
                ["--album", str(alb), "--mode", "scan", "--check", "duplicates"],
                ["--album", str(alb), "--mode", "apply", "--check", "integrity"],
                ["--album", str(alb), "--mode", "undo", "--check", "duplicates"],
                ["--album", str(alb), "--mode", "scan", "--dry-run"],
                ["--album", str(alb), "--mode", "scan", "--changed-list", "x"],
                [
                    "--album",
                    str(alb),
                    "--mode",
                    "apply",
                    "--dry-run",
                    "--changed-list",
                    "x",
                ],
                ["--album", str(alb), "--mode", "scan", "--json", "--progress-lines"],
                ["--album", str(alb), "--mode", "scan", "--check", "unknown"],
                ["--album", str(alb), "--mode", "scan", "--check", " , "],
            ]
            for argv in bad_cases:
                with self.assertRaises(SystemExit) as ctx:
                    self._run(argv)
                self.assertEqual(ctx.exception.code, 2, msg=f"failed for {argv}")


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
