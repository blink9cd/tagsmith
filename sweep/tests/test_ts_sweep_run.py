"""Unit and live-child tests for sweep ledger, child runner, apply sweep, and accept."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from mutagen.id3 import ID3, TENC, TIT2

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_SRC = _SWEEP_ROOT.parent / "album" / "src"
for _entry in (str(_SWEEP_ROOT / "src"), str(_ALBUM_SRC)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import ts_sweep_located  # noqa: E402, F401 - puts album and shared libraries on sys.path
import ak_exit  # noqa: E402 - follows sys.path bootstrap
import ak_sweep_child  # noqa: E402 - follows sys.path bootstrap
import ak_sweep_run  # noqa: E402 - follows sys.path bootstrap
import run_lock  # noqa: E402 - follows sys.path bootstrap
import ts_rules  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_accept  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_child  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_ledger  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_run  # noqa: E402 - follows sys.path bootstrap

#: Minimal valid MPEG audio frame payload for synthetic MP3 test fixtures.
_MINIMAL_MP3_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413
#: Fixed UTC timestamp for deterministic tests.
_FIXED_NOW = datetime(2026, 12, 13, 18, 0, 0, tzinfo=UTC)


def _write_mp3(path: Path, frames: list[object] | None = None) -> None:
    """Write a synthetic MP3 at *path* with optional ID3v2 *frames*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_MINIMAL_MP3_AUDIO)
    if frames:
        id3 = ID3()
        for frame in frames:
            id3.add(frame)
        id3.save(path)


class SweepRunAndAcceptLiveTest(unittest.TestCase):
    """End-to-end live child tests for apply, resume, rules invalidation, and accept."""

    def test_apply_skips_clean_runs_live_child_resumes_and_accepts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            state_dir = root / "state"
            rules_v1 = root / "rules_v1.toml"
            rules_v2 = root / "rules_v2.toml"
            changed_list = root / "changed.txt"

            clean_album = library / "ArtistA" / "CleanAlbum"
            dirty_album = library / "ArtistB" / "DirtyAlbum"
            _write_mp3(clean_album / "01.mp3", [TIT2(encoding=3, text=["Clean"])])
            _write_mp3(
                dirty_album / "01.mp3",
                [
                    TIT2(encoding=3, text=["Caf\u00e9"]),
                    TENC(encoding=3, text=["TestEnc"]),
                ],
            )
            rules_v1.write_bytes(b'schema = 1\n[fields]\nremove = ["TENC"]\n')
            rules_v2.write_bytes(
                b'schema = 1\n[fields]\nremove = ["TENC"]\n'
                b'[characters]\npreset = "keys_only"\n'
            )
            env = {
                "XDG_STATE_HOME": str(state_dir),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "HOME": str(root),
            }
            wiring = ts_sweep_run.SweepWiring(
                run_child=ts_sweep_child.run_album_child,
                sleep=lambda _s: None,
                now=lambda: _FIXED_NOW,
                environ=env,
                python=sys.executable,
            )

            # First pass with rules_v1: skips clean_album, runs live child on dirty_album.
            progress: list[str] = []
            report1 = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(
                    library=library,
                    rules_path=rules_v1,
                    changed_list=changed_list,
                ),
                wiring,
                progress.append,
            )
            self.assertEqual(report1.stop, ak_sweep_run.StopReason.FINISHED)
            self.assertFalse(report1.has_errors)
            self.assertEqual(report1.skipped_clean, 1)
            self.assertEqual(len(report1.visited), 1)
            self.assertEqual(report1.visited[0].status, ts_sweep_ledger.VisitStatus.OK)
            self.assertEqual(report1.visited[0].changed, 1)
            self.assertFalse((clean_album / ".tagsmith").exists())
            self.assertTrue((dirty_album / ".tagsmith").exists())

            text1 = ts_sweep_run.format_apply_sweep_text(report1, prog="sweep.py")
            self.assertIn("ArtistB/DirtyAlbum", text1)
            payload1 = json.loads(ts_sweep_run.format_apply_sweep_json(report1))
            self.assertEqual(payload1["mode"], "apply")
            self.assertEqual(len(payload1["visited"]), 1)

            listed = [
                line
                for line in changed_list.read_text(encoding="utf-8").splitlines()
                if line
            ]
            self.assertEqual(listed, [str((dirty_album / "01.mp3").resolve())])

            # Second pass with same rules_v1: both albums skipped as already done.
            report2 = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(library=library, rules_path=rules_v1),
                wiring,
                progress.append,
            )
            self.assertEqual(report2.skipped_done, 2)
            self.assertEqual(report2.visited, ())
            text2 = ts_sweep_run.format_apply_sweep_text(report2, prog="sweep.py")
            self.assertIn("0 albums visited", text2)

            # Third pass with rules_v2 (different rules_digest): dirty_album re-visited.
            report3 = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(library=library, rules_path=rules_v2),
                wiring,
                progress.append,
            )
            self.assertEqual(report3.skipped_done, 0)
            self.assertEqual(len(report3.visited), 1)
            self.assertEqual(report3.visited[0].changed, 1)
            id3_after = ID3(dirty_album / "01.mp3")
            self.assertEqual(id3_after["TIT2"].text, ["Cafe"])

            # Fourth pass with --restart ignores prior done records.
            report4 = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(
                    library=library,
                    rules_path=rules_v2,
                    restart=True,
                ),
                wiring,
                progress.append,
            )
            self.assertEqual(report4.skipped_done, 0)
            self.assertEqual(report4.skipped_clean, 2)

            # Accept dry-run first (JSON mode with emit=None), then live accept.
            accept_wiring = ts_sweep_accept.AcceptWiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _FIXED_NOW,
                environ=env,
            )
            notices: list[str] = []
            dry_tally = ts_sweep_accept.run_accept_sweep(
                library,
                dry_run=True,
                wiring=accept_wiring,
                prog="sweep.py",
                emit=None,
                notice=notices.append,
            )
            self.assertEqual(dry_tally.cleared, 1)
            dry_text = ts_sweep_accept.format_accept_sweep_text(dry_tally)
            self.assertIn("dry run only", dry_text)
            dry_json = json.loads(
                ts_sweep_accept.format_accept_sweep_json(library, dry_tally)
            )
            self.assertTrue(dry_json["dry_run"])

            emitted: list[str] = []
            tally = ts_sweep_accept.run_accept_sweep(
                library,
                dry_run=False,
                wiring=accept_wiring,
                prog="sweep.py",
                emit=emitted.append,
                notice=notices.append,
            )
            self.assertFalse(tally.failed)
            self.assertEqual(tally.cleared, 1)
            self.assertEqual(tally.no_run, 1)
            self.assertFalse((dirty_album / ".tagsmith").exists())


class SweepRunEdgeCasesTest(unittest.TestCase):
    """Cover failure/timeout/interrupt statuses, dry-run, restart, and ledger errors."""

    def test_statuses_stop_after_dry_run_corrupt_ledger_and_linked_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            outside = root / "outside"
            state_dir = root / "state"
            rules_path = root / "rules.toml"
            rules_path.write_bytes(b'schema = 1\n[fields]\nremove = ["TENC"]\n')

            clean = library / "Artist" / "00Clean"
            a1 = library / "Artist" / "01TrackErr"
            a2 = library / "Artist" / "02Timeout"
            a3 = library / "Artist" / "03Interrupt"
            a4 = library / "Artist" / "04OSError"
            a5 = library / "Artist" / "05Failed"
            _write_mp3(clean / "01.mp3", [TIT2(encoding=3, text=["Clean"])])
            for album in (a1, a2, a3, a4, a5, outside):
                _write_mp3(album / "01.mp3", [TENC(encoding=3, text=["Junk"])])
            try:
                os.symlink(
                    outside, library / "Artist" / "06Link", target_is_directory=True
                )
            except OSError:  # pragma: no cover - symlink privilege absent on Windows
                self.skipTest("symlinks not supported in this environment")

            env = {
                "XDG_STATE_HOME": str(state_dir),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "HOME": str(root),
            }
            ledger = ts_sweep_ledger.ledger_path(library, env)
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_bytes(b"not-valid-json\n")

            results: Iterator[ak_sweep_child.ChildResult | OSError] = iter(
                [
                    ak_sweep_child.ChildResult(exit_code=ak_exit.EXIT_TRACK_ERRORS),
                    ak_sweep_child.ChildResult(exit_code=1, timed_out=True),
                    ak_sweep_child.ChildResult(exit_code=ak_exit.EXIT_INTERRUPTED),
                    OSError("spawn failed"),
                    ak_sweep_child.ChildResult(exit_code=ak_exit.EXIT_CANNOT_RUN),
                ]
            )

            def _fake_child(
                _argv: Sequence[str],
                _timeout: float,
                /,
                *,
                env: ak_sweep_child.ChildEnv = None,
            ) -> ak_sweep_child.ChildResult:
                nxt = next(results)
                if isinstance(nxt, OSError):
                    raise nxt
                return nxt

            wiring = ts_sweep_run.SweepWiring(
                run_child=_fake_child,
                sleep=lambda _s: None,
                now=lambda: _FIXED_NOW,
                environ=env,
            )
            progress: list[str] = []

            # Dry-run skips clean without writing ledger and stops on interrupt.
            dry_report = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(
                    library=library,
                    rules_path=rules_path,
                    dry_run=True,
                ),
                wiring,
                progress.append,
            )
            self.assertEqual(dry_report.stop, ak_sweep_run.StopReason.INTERRUPTED)
            self.assertEqual(dry_report.skipped_clean, 1)
            self.assertEqual(dry_report.skipped_linked, 1)
            self.assertEqual(len(dry_report.ledger_problems), 1)
            self.assertEqual(
                [v.status for v in dry_report.visited],
                [
                    ts_sweep_ledger.VisitStatus.TRACK_ERRORS,
                    ts_sweep_ledger.VisitStatus.TIMED_OUT,
                    ts_sweep_ledger.VisitStatus.INTERRUPTED,
                ],
            )
            self.assertTrue(dry_report.has_errors)

            # Second run with remaining 2 outcomes (OSError -> FAILED, exit 2 -> FAILED)
            # and stop_after=2 hits StopReason.REFUSALS.
            def _fake_dirs(_lib: Path, on_skip: object = None) -> list[Path]:
                if callable(on_skip):
                    on_skip("LockedArtist")
                return [a4, a5]

            with mock.patch.object(
                ts_sweep_run.library_walk, "album_dirs", side_effect=_fake_dirs
            ):
                refusal_report = ts_sweep_run.run_apply_sweep(
                    ts_sweep_run.ApplySweepOptions(
                        library=library,
                        rules_path=rules_path,
                        dry_run=True,
                        stop_after=2,
                    ),
                    wiring,
                    progress.append,
                )
            self.assertEqual(refusal_report.stop, ak_sweep_run.StopReason.REFUSALS)
            self.assertEqual(
                [v.status for v in refusal_report.visited],
                [
                    ts_sweep_ledger.VisitStatus.FAILED,
                    ts_sweep_ledger.VisitStatus.FAILED,
                ],
            )
            self.assertTrue(any("LockedArtist" in msg for msg in progress))

            # Exercise accept's on_skip callback too.
            accept_notices: list[str] = []
            with mock.patch.object(
                ts_sweep_accept.ts_sweep_links.library_walk,
                "album_dirs",
                side_effect=_fake_dirs,
            ):
                ts_sweep_accept.run_accept_sweep(
                    library,
                    dry_run=True,
                    wiring=ts_sweep_accept.AcceptWiring(
                        acquire_lock=run_lock.acquire,
                        now=lambda: _FIXED_NOW,
                        environ=env,
                    ),
                    prog="sweep.py",
                    emit=None,
                    notice=accept_notices.append,
                )
            self.assertTrue(any("LockedArtist" in msg for msg in accept_notices))

    def test_restart_limit_clears_ledger_so_resume_visits_remaining(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            rules_path = root / "rules.toml"
            rules_path.write_bytes(b'schema = 1\n[fields]\nremove = ["TENC"]\n')
            _write_mp3(
                library / "Artist" / "Album1" / "01.mp3",
                [TENC(encoding=3, text=["Junk"])],
            )
            _write_mp3(
                library / "Artist" / "Album2" / "01.mp3",
                [TENC(encoding=3, text=["Junk"])],
            )
            env = {
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "HOME": str(root),
            }
            digest = ts_rules.load_rules(rules_path, env).digest
            ledger = ts_sweep_ledger.ledger_path(library, env)
            for name in ("Artist/Album1", "Artist/Album2"):
                ts_sweep_ledger.append_record(
                    ledger,
                    ts_sweep_ledger.VisitRecord(
                        album=name,
                        status=ts_sweep_ledger.VisitStatus.OK,
                        rules_digest=digest,
                        exit_code=0,
                        recorded_at="2026-12-13T17:00:00Z",
                    ),
                )
            wiring = ts_sweep_run.SweepWiring(
                run_child=lambda _a, _t, /, *, env=None: ak_sweep_child.ChildResult(
                    exit_code=ak_exit.EXIT_OK
                ),
                sleep=lambda _s: None,
                now=lambda: _FIXED_NOW,
                environ=env,
            )

            # --restart --dry-run must leave prior ledger intact.
            dry = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(
                    library=library, rules_path=rules_path, dry_run=True, restart=True
                ),
                wiring,
                lambda _m: None,
            )
            self.assertEqual(len(dry.visited), 2)
            self.assertEqual(len(ts_sweep_ledger.read_ledger(ledger)[0]), 2)

            # Live --restart --limit 1 clears prior ledger and visits only Album1.
            restarted = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(
                    library=library, rules_path=rules_path, restart=True, limit=1
                ),
                wiring,
                lambda _m: None,
            )
            self.assertEqual(restarted.stop, ak_sweep_run.StopReason.LIMIT)
            self.assertEqual([v.album for v in restarted.visited], ["Artist/Album1"])

            # Subsequent resume skips Album1 and visits Album2.
            resumed = ts_sweep_run.run_apply_sweep(
                ts_sweep_run.ApplySweepOptions(library=library, rules_path=rules_path),
                wiring,
                lambda _m: None,
            )
            self.assertEqual(resumed.stop, ak_sweep_run.StopReason.FINISHED)
            self.assertEqual(resumed.skipped_done, 1)
            self.assertEqual([v.album for v in resumed.visited], ["Artist/Album2"])

    def test_clean_album_ledger_oserror_halts_with_stop_reason_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            rules_path = root / "rules.toml"
            rules_path.write_bytes(b'schema = 1\n[fields]\nremove = ["TENC"]\n')
            _write_mp3(
                library / "Artist" / "01Dirty" / "01.mp3",
                [TENC(encoding=3, text=["Junk"])],
            )
            _write_mp3(
                library / "Artist" / "02Clean" / "01.mp3",
                [TIT2(encoding=3, text=["Plain"])],
            )
            env = {
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "HOME": str(root),
            }
            wiring = ts_sweep_run.SweepWiring(
                run_child=lambda _a, _t, /, *, env=None: ak_sweep_child.ChildResult(
                    exit_code=ak_exit.EXIT_OK
                ),
                sleep=lambda _s: None,
                now=lambda: _FIXED_NOW,
                environ=env,
            )
            real_append = ts_sweep_ledger.append_record

            def _fail_on_clean(path: Path, record: ts_sweep_ledger.VisitRecord) -> None:
                if record.status is ts_sweep_ledger.VisitStatus.CLEAN:
                    raise OSError("disk full")
                real_append(path, record)

            progress: list[str] = []
            with mock.patch.object(
                ts_sweep_ledger, "append_record", side_effect=_fail_on_clean
            ):
                report = ts_sweep_run.run_apply_sweep(
                    ts_sweep_run.ApplySweepOptions(
                        library=library, rules_path=rules_path
                    ),
                    wiring,
                    progress.append,
                )
            self.assertEqual(report.stop, ak_sweep_run.StopReason.LEDGER)
            self.assertEqual([v.album for v in report.visited], ["Artist/01Dirty"])
            self.assertEqual(report.skipped_clean, 0)
            self.assertEqual(report.remaining, 1)
            self.assertTrue(
                any("the ledger cannot be read or written" in msg for msg in progress)
            )


if __name__ == "__main__":
    unittest.main()
