"""Regression tests for `--library` resilience, report error surfacing, and strict JSON."""

from __future__ import annotations

import contextlib
import io
import json
import math
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

from mutagen.id3 import ID3, TCON, TIT2, TPE1

_HERE = Path(__file__).resolve().parent
_TOOL = _HERE.parent
if str(_TOOL) not in sys.path:
    sys.path.insert(0, str(_TOOL))

import health  # noqa: E402 - import follows tool root bootstrap

_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _write_track(path: Path, artist: str, title: str, genre: str) -> Path:
    """Write a minimal MP3 with TPE1, TIT2, and TCON frames."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME * 4)
    tags = ID3()
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TCON(encoding=3, text=[genre]))
    tags.save(path, v2_version=4)
    return path


def _fake_runner(_args: Sequence[str], _timeout: float) -> tuple[int, bytes, bytes]:
    """Fake external command runner returning zero exit."""
    return 0, b"", b""


class TestHealthResilienceAndReporting(unittest.TestCase):
    """Bulk `--library` resilience, pre-flight tool checks, and full error reporting."""

    def _run(
        self, argv: Sequence[str], *, wiring: health.Wiring
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = health.main(argv, wiring=wiring, prog="health")
        return code, out.getvalue(), err.getvalue()

    def test_library_preflights_mp3gain_before_modifying_any_album(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            t1 = _write_track(lib / "A" / "Alb1" / "01.mp3", "A", "S", "Punk-Pop")
            orig = t1.read_bytes()
            rules = root / "rules.toml"
            rules.write_bytes(b'schema = 1\n[genres.map]\n"Punk-Pop" = "Pop Punk"\n')

            wiring = health.Wiring(
                which=lambda _name: None,
                run_command=_fake_runner,
                acquire_lock=health.ak_album.acquire_album_lock,
                environ={},
            )
            code, _out, err = self._run(
                [
                    "--library",
                    str(lib),
                    "--mode",
                    "apply",
                    "--check",
                    "genres,gain",
                    "--rules",
                    str(rules),
                ],
                wiring=wiring,
            )
            self.assertEqual(code, health.EXIT_CANNOT_RUN)
            self.assertIn("mp3gain", err)
            # Pre-flight refused before genres could mutate Alb1.
            self.assertEqual(t1.read_bytes(), orig)

    def test_library_apply_continues_past_locked_album_and_writes_changed_list(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            alb1 = lib / "Band" / "Alb1"
            alb2 = lib / "Band" / "Alb2"
            _write_track(alb1 / "01.mp3", "Band", "S1", "Punk-Pop")
            t2 = _write_track(alb2 / "01.mp3", "Band", "S2", "Punk-Pop")
            rules = root / "rules.toml"
            rules.write_bytes(b'schema = 1\n[genres.map]\n"Punk-Pop" = "Pop Punk"\n')
            changed_list = root / "changed.txt"

            def lock_fail_alb1(lock_path: Path) -> health.ak_album.HeldLock | None:
                if lock_path.parent.parent == alb1:
                    return None
                return health.ak_album.acquire_album_lock(lock_path)

            wiring = health.Wiring(
                which=lambda name: f"/fake/{name}",
                run_command=_fake_runner,
                acquire_lock=lock_fail_alb1,
                environ={},
            )
            code, out, _err = self._run(
                [
                    "--library",
                    str(lib),
                    "--mode",
                    "apply",
                    "--rules",
                    str(rules),
                    "--changed-list",
                    str(changed_list),
                ],
                wiring=wiring,
            )
            self.assertEqual(code, health.EXIT_TRACK_ERRORS)
            self.assertIn("error:", out)
            self.assertIn(str(t2), changed_list.read_text(encoding="utf-8"))
            self.assertIn(
                "changed 1 · unchanged 0 · errors 2", out.strip().splitlines()[-1]
            )

    def test_scan_and_action_reports_surface_all_errors_and_forbid_nan(self) -> None:
        alb = Path("/album")
        scan = health.th_report.ScanSummary(
            target=alb,
            checks=("duplicates", "genres"),
            album_count=1,
            duplicates=health.th_duplicates.DuplicateReport(
                groups=(),
                album_pairs=(),
                skipped_unreadable=(alb / "bad_dup.mp3",),
            ),
            genres=health.th_genres.GenreScanReport(
                counts=(),
                near_duplicates=(),
                non_canonical=(),
                mappable_tracks=0,
                errors=((alb / "bad_genre.mp3", "corrupt tag"),),
            ),
        )
        scan_text = health.th_report.format_scan_text(scan)
        self.assertIn("bad_dup.mp3", scan_text)
        self.assertIn("bad_genre.mp3", scan_text)
        scan_doc = json.loads(health.th_report.format_scan_json(scan))
        self.assertEqual(
            scan_doc["duplicates"]["skipped_unreadable"], [str(alb / "bad_dup.mp3")]
        )
        self.assertEqual(
            scan_doc["genres"]["errors"],
            [{"path": str(alb / "bad_genre.mp3"), "error": "corrupt tag"}],
        )

        # NaN must be rejected by allow_nan=False.
        nan_scan = health.th_report.ScanSummary(
            target=alb,
            checks=("gain",),
            album_count=1,
            gain=(health.th_gain.AlbumGainScan(alb, "ok", 1, implied_db=math.nan),),
        )
        with self.assertRaises(ValueError):
            health.th_report.format_scan_json(nan_scan)

        # Action JSON surfaces both gain_actions and genre_actions errors.
        act = health.th_report.ActionSummary(
            mode="apply",
            target=alb,
            checks=("gain", "genres"),
            dry_run=False,
            changed_count=0,
            unchanged_count=0,
            error_count=2,
            gain_actions=(
                health.th_gain.AlbumGainAction(alb, "error", detail="mp3gain failed"),
            ),
            genre_actions=(
                health.th_genres.AlbumGenreAction(
                    alb, "error", errors=(("01.mp3", "bad id3"),)
                ),
            ),
        )
        act_doc = json.loads(health.th_report.format_action_json(act))
        joined = "\n".join(act_doc["errors"])
        self.assertIn("mp3gain failed", joined)
        self.assertIn("bad id3", joined)

    def test_single_album_genre_lock_held_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            alb = root / "Band" / "Alb"
            _write_track(alb / "01.mp3", "Band", "S1", "Punk-Pop")
            rules = root / "rules.toml"
            rules.write_bytes(b'schema = 1\n[genres.map]\n"Punk-Pop" = "Pop Punk"\n')
            wiring = health.Wiring(
                which=lambda name: f"/fake/{name}",
                run_command=_fake_runner,
                acquire_lock=lambda _p: None,
                environ={},
            )
            code, _out, _err = self._run(
                [
                    "--album",
                    str(alb),
                    "--mode",
                    "apply",
                    "--check",
                    "genres",
                    "--rules",
                    str(rules),
                ],
                wiring=wiring,
            )
            self.assertEqual(code, health.EXIT_CANNOT_RUN)

    def test_gain_dry_run_and_prior_history_edge_cases(self) -> None:
        from mutagen.apev2 import APEv2

        tg = health.th_gain
        self.assertIsNone(tg._parse_undo_steps(None))
        self.assertIsNone(tg._parse_undo_steps("bad"))
        self.assertIsNone(tg._parse_undo_steps("a,b,N"))
        self.assertIsNone(tg._parse_undo_steps("+001,+002,N"))

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t_ape_other = album / "other.mp3"
            t_ape_other.write_bytes(_FRAME * 4)
            ape = APEv2()
            ape["COMMENT"] = "no undo key"
            ape.save(t_ape_other)
            self.assertIsNone(tg._read_mp3gain_undo(t_ape_other))

            # Dry-run on missing file -> error; dry-run on clean track -> unchanged.
            self.assertEqual(
                tg.apply_album_gain(
                    album, [album / "missing.mp3"], dry_run=True
                ).status,
                "error",
            )
            t_ok = album / "ok.mp3"
            t_ok.write_bytes(_FRAME * 4)
            ok_ape = APEv2()
            ok_ape["MP3GAIN_UNDO"] = "+003,+003,N"
            ok_ape["REPLAYGAIN_ALBUM_GAIN"] = "-9.50 dB"
            ok_ape.save(t_ok)
            self.assertEqual(
                tg.apply_album_gain(album, [t_ok], target_db=99.0, dry_run=True).status,
                "unchanged",
            )

            # Prior-history undo edge cases: delta == 0 (no -g call), bad undo tag, -g failure.
            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True)
            marker.write_bytes(
                json.dumps(
                    {
                        "pending": True,
                        "tracks": ["ok.mp3"],
                        "prior_undo": {"ok.mp3": "+003,+003,N"},
                    }
                ).encode("utf-8")
            )
            calls: list[list[str]] = []

            def rec_runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                calls.append(list(args))
                return 0, b"", b""

            res_zero = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=rec_runner,
            )
            self.assertEqual(res_zero.status, "unchanged")
            self.assertEqual(calls, [])

            # Unparseable post MP3GAIN_UNDO -> error.
            marker.write_bytes(
                json.dumps(
                    {
                        "pending": True,
                        "tracks": ["other.mp3"],
                        "prior_undo": {"other.mp3": "+002,+002,N"},
                    }
                ).encode("utf-8")
            )
            res_bad = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=_fake_runner,
            )
            self.assertEqual(res_bad.status, "error")

            # -g failure propagates error.
            marker.write_bytes(
                json.dumps(
                    {
                        "pending": True,
                        "tracks": ["ok.mp3"],
                        "prior_undo": {"ok.mp3": "+001,+001,N"},
                    }
                ).encode("utf-8")
            )
            res_gfail = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=lambda _a, _t: (1, b"", b"g-fail\n"),
            )
            self.assertEqual(res_gfail.status, "error")
            self.assertIn("g-fail", res_gfail.detail or "")


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
