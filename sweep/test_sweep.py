"""Entry-point bootstrap, CLI dispatch, option validation, and `load_tests` hook.

`check_all` prunes `tests/` and `src/` by name and discovers tests through this file, so
`load_tests` folds every `test_*.py` module under `tests/` into this module's suite.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from mutagen.id3 import ID3, TENC, TIT2

_TOOL_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(_TOOL_ROOT), str(_TOOL_ROOT / "tests")]

import sweep  # noqa: E402 - bootstraps src/, album/src, and shared libraries
import ak_accept  # noqa: E402 - import follows sweep bootstrap
import ak_exit  # noqa: E402 - import follows sweep bootstrap
import ak_sweep_base  # noqa: E402 - import follows sweep bootstrap
import ak_sweep_run  # noqa: E402 - import follows sweep bootstrap
import run_lock  # noqa: E402 - import follows sweep bootstrap
import ts_sweep_accept  # noqa: E402 - import follows sweep bootstrap
import ts_sweep_child  # noqa: E402 - import follows sweep bootstrap
import ts_sweep_run  # noqa: E402 - import follows sweep bootstrap

#: Maximum seconds allowed for the isolated interpreter bootstrap probe.
_PROBE_TIMEOUT_S = 60
#: Minimal valid MPEG audio frame payload for synthetic MP3 test fixtures.
_MINIMAL_MP3_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413
#: Fixed UTC timestamp for deterministic CLI tests.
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


def _grouped_suite() -> unittest.TestSuite:
    """Discover every `test_*.py` module under `tests/`."""
    suite_dir = _TOOL_ROOT / "tests"
    return unittest.TestLoader().discover(
        str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
    )


class SweepBootstrapTest(unittest.TestCase):
    """Importing `sweep` puts `src/`, `album/src`, and shared libraries on `sys.path`."""

    def test_src_dir_points_beside_entry_point(self) -> None:
        self.assertEqual(sweep.SRC_DIR, _TOOL_ROOT / "src")

    def test_help_formatting_in_process_and_isolated_subprocess(self) -> None:
        in_proc_help = sweep.build_parser("sweep.py").format_help()
        self.assertIn("(default: scan)", " ".join(in_proc_help.split()))
        self.assertIn("(default: 0.0)", " ".join(in_proc_help.split()))

        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "found.txt"
            probe = (
                "import sys, pathlib; sys.path.insert(0, sys.argv[1]); "
                "import sweep, ts_sweep_run; "
                "pathlib.Path(sys.argv[2]).write_text("
                "ts_sweep_run.__file__, encoding='utf-8')"
            )
            subprocess.run(
                [sys.executable, "-B", "-I", "-c", probe, str(_TOOL_ROOT), str(report)],
                check=True,
                cwd=tmp,
                timeout=_PROBE_TIMEOUT_S,
            )
            self.assertEqual(
                Path(report.read_text(encoding="utf-8")).parent, sweep.SRC_DIR
            )

            help_out = Path(tmp) / "help.txt"
            help_probe = (
                "import sys, pathlib; sys.path.insert(0, sys.argv[1]); "
                "import sweep; "
                "pathlib.Path(sys.argv[2]).write_text("
                "sweep.build_parser('sweep.py').format_help(), "
                "encoding='utf-8', newline='\\n')"
            )
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-I",
                    "-c",
                    help_probe,
                    str(_TOOL_ROOT),
                    str(help_out),
                ],
                check=True,
                cwd=tmp,
                timeout=_PROBE_TIMEOUT_S,
            )
            help_text = help_out.read_text(encoding="utf-8")
            for flag in (
                "--library",
                "--mode",
                "--rules",
                "--dry-run",
                "--limit",
                "--pause-seconds",
                "--stop-after",
                "--restart",
                "--changed-list",
                "--json",
            ):
                self.assertIn(flag, help_text)
            normalized_help = " ".join(help_text.split())
            self.assertIn("(default: scan)", normalized_help)
            self.assertIn("Prerequisites:", help_text)
            self.assertNotIn("tag_refresh", help_text)
            self.assertNotIn("Music.app", help_text)


class SweepCliTest(unittest.TestCase):
    """Exercise `sweep.main` across modes, option validation, and exit codes."""

    def test_refuse_misplaced_options(self) -> None:
        cases = [
            ["--library", "/lib", "--mode", "accept", "--rules", "r.toml"],
            ["--library", "/lib", "--mode", "scan", "--dry-run"],
            ["--library", "/lib", "--mode", "scan", "--limit", "1"],
            ["--library", "/lib", "--mode", "scan", "--pause-seconds", "1"],
            ["--library", "/lib", "--mode", "scan", "--stop-after", "1"],
            ["--library", "/lib", "--mode", "scan", "--restart"],
            ["--library", "/lib", "--mode", "scan", "--changed-list", "c.txt"],
            [
                "--library",
                "/lib",
                "--mode",
                "apply",
                "--dry-run",
                "--changed-list",
                "c.txt",
            ],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    sweep.main(argv, prog="sweep.py")
                self.assertEqual(ctx.exception.code, 2)

    def test_scan_apply_and_accept_modes_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            album = library / "Artist" / "Album"
            rules = root / "rules.toml"
            _write_mp3(
                album / "01.mp3",
                [TIT2(encoding=3, text=["Title"]), TENC(encoding=3, text=["Enc"])],
            )
            rules.write_bytes(b'schema = 1\n[fields]\nremove = ["TENC"]\n')
            env = {
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "HOME": str(root),
            }
            sw = ts_sweep_run.SweepWiring(
                run_child=ts_sweep_child.run_album_child,
                sleep=lambda _s: None,
                now=lambda: _FIXED_NOW,
                environ=env,
            )
            aw = ts_sweep_accept.AcceptWiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _FIXED_NOW,
                environ=env,
            )

            out = io.StringIO()
            with redirect_stdout(out):
                code = sweep.main(
                    [
                        "--library",
                        str(library),
                        "--mode",
                        "scan",
                        "--rules",
                        str(rules),
                    ],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertIn("TENC", out.getvalue())

            out = io.StringIO()
            with redirect_stdout(out):
                code = sweep.main(
                    [
                        "--library",
                        str(library),
                        "--mode",
                        "scan",
                        "--rules",
                        str(rules),
                        "--json",
                    ],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertEqual(json.loads(out.getvalue())["mode"], "scan")

            out = io.StringIO()
            with redirect_stdout(out):
                code = sweep.main(
                    [
                        "--library",
                        str(library),
                        "--mode",
                        "apply",
                        "--rules",
                        str(rules),
                        "--dry-run",
                        "--json",
                    ],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertEqual(json.loads(out.getvalue())["mode"], "apply")

            out = io.StringIO()
            changed_path = root / "changed.txt"
            with redirect_stdout(out):
                code = sweep.main(
                    [
                        "--library",
                        str(library),
                        "--mode",
                        "apply",
                        "--rules",
                        str(rules),
                        "--changed-list",
                        str(changed_path),
                    ],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertIn("Artist/Album", out.getvalue())
            self.assertTrue(changed_path.exists())

            out = io.StringIO()
            with redirect_stdout(out):
                code = sweep.main(
                    [
                        "--library",
                        str(library),
                        "--mode",
                        "accept",
                        "--dry-run",
                        "--json",
                    ],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertEqual(json.loads(out.getvalue())["mode"], "accept")

            out = io.StringIO()
            with redirect_stdout(out):
                code = sweep.main(
                    ["--library", str(library), "--mode", "accept"],
                    sweep_wiring=sw,
                    accept_wiring=aw,
                    prog="sweep.py",
                )
            self.assertEqual(code, sweep.EXIT_OK)
            self.assertIn("cleared 1", out.getvalue())

    def test_apply_exit_codes_and_error_handlers(self) -> None:
        base_kwargs: dict[str, object] = {
            "library": Path("/lib"),
            "dry_run": False,
            "rules_digest": "a" * 64,
            "ledger": Path("/state/ledger.jsonl"),
            "albums_total": 1,
            "skipped_done": 0,
            "skipped_clean": 0,
            "skipped_linked": 0,
            "visited": (),
            "dropped": (),
            "remaining": 0,
            "ledger_problems": (),
        }
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(
                sweep._apply_exit_code(
                    ts_sweep_run.ApplySweepReport(
                        stop=ak_sweep_run.StopReason.LEDGER,
                        **base_kwargs,  # type: ignore[arg-type]
                    ),
                    "sweep.py",
                ),
                sweep.EXIT_RECORD_NOT_WRITTEN,
            )
            self.assertEqual(
                sweep._apply_exit_code(
                    ts_sweep_run.ApplySweepReport(
                        stop=ak_sweep_run.StopReason.FINISHED,
                        changed_list_error="disk full",
                        **base_kwargs,  # type: ignore[arg-type]
                    ),
                    "sweep.py",
                ),
                sweep.EXIT_RECORD_NOT_WRITTEN,
            )
            self.assertEqual(
                sweep._apply_exit_code(
                    ts_sweep_run.ApplySweepReport(
                        stop=ak_sweep_run.StopReason.INTERRUPTED,
                        **base_kwargs,  # type: ignore[arg-type]
                    ),
                    "sweep.py",
                ),
                sweep.EXIT_INTERRUPTED,
            )
            self.assertEqual(
                sweep._apply_exit_code(
                    ts_sweep_run.ApplySweepReport(
                        stop=ak_sweep_run.StopReason.REFUSALS,
                        **base_kwargs,  # type: ignore[arg-type]
                    ),
                    "sweep.py",
                ),
                sweep.EXIT_TRACK_ERRORS,
            )

        # Exception handlers in main()
        err = io.StringIO()
        with (
            redirect_stderr(err),
            mock.patch.object(
                sweep,
                "_dispatch",
                side_effect=ak_sweep_base.SweepLockError("locked"),
            ),
        ):
            self.assertEqual(
                sweep.main(["--library", "/lib"], prog="sweep.py"),
                sweep.EXIT_CANNOT_RUN,
            )
        with (
            redirect_stderr(err),
            mock.patch.object(
                sweep,
                "_dispatch",
                side_effect=ak_exit.ReportNotWrittenError("broken pipe"),
            ),
        ):
            self.assertEqual(
                sweep.main(["--library", "/lib"], prog="sweep.py"),
                sweep.EXIT_RECORD_NOT_WRITTEN,
            )
        with (
            redirect_stderr(err),
            mock.patch.object(sweep, "_dispatch", side_effect=KeyboardInterrupt),
        ):
            self.assertEqual(
                sweep.main(["--library", "/lib"], prog="sweep.py"),
                sweep.EXIT_INTERRUPTED,
            )

        # Failed accept tally returns EXIT_TRACK_ERRORS.
        failed_tally = ak_accept.AcceptTally(apply=True, refused_albums=1)
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(
                ts_sweep_accept, "run_accept_sweep", return_value=failed_tally
            ),
        ):
            self.assertEqual(
                sweep.main(["--library", "/lib", "--mode", "accept"], prog="sweep.py"),
                sweep.EXIT_TRACK_ERRORS,
            )


def load_tests(
    _loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold every grouped suite in `tests/` beside this module's tests."""
    return unittest.TestSuite([tests, _grouped_suite()])


if __name__ == "__main__":
    unittest.main()
