"""Tests for `art.py`: options, dispatch, exit codes, and the subprocess boundary.

`load_tests` folds every `tests/test_*.py` module of the art tool into one suite, because
`check_all` prunes `tests/` and `src/` by name and discovers tests through this file.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_TOOL_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(_TOOL_ROOT), str(_TOOL_ROOT / "tests")]

import art  # noqa: E402 - import follows the sys.path bootstrap above
import art_cli_case  # noqa: E402 - beside the art_fixtures module
import art_fixtures as af  # noqa: E402 - beside the art_fixtures module
import bounded_run  # noqa: E402 - on sys.path through art's bootstrap
import ta_modes  # noqa: E402 - on sys.path through art's bootstrap

_TIMEOUT_S = 120.0


class CliTest(art_cli_case.CliCase):
    def test_scan_reports_findings(self) -> None:
        code, out, _err = self.run_art("--mode", "scan")
        self.assertIn("metadata", out)
        self.assertEqual(code, 0)

    def test_scan_json_lists_findings(self) -> None:
        code, out, _err = self.run_art("--mode", "scan", "--json")
        self.assertEqual(code, 0)
        self.assertIn("has_metadata", [f["check"] for f in json.loads(out)["findings"]])

    def test_misplaced_options_are_refused(self) -> None:
        cases = (
            ("--mode", "scan", "--square"),
            ("--mode", "find", "--cover", "candidate"),
            ("--mode", "undo", "--force"),
            ("--mode", "scan", "--run-id", "x"),
            ("--mode", "apply", "--sources", "s.toml"),
            ("--mode", "prune", "--rules", "r.toml"),
            ("--mode", "scan", "--changed-list", "c.txt"),
            ("--mode", "scan", "--dry-run"),
            ("--mode", "scan", "--shrink"),
            ("--mode", "scan", "--crop", "split"),
        )
        for argv in cases:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                self.run_art(*argv)
            self.assertEqual(caught.exception.code, 2)

    def test_misplaced_option_names_the_modes_that_take_it(self) -> None:
        _out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            art.main(["--album", "x", "--square"], wiring=self.wiring())
        self.assertIn("--square is only valid with --mode apply", err.getvalue())

    def test_crop_needs_cover_or_square(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            art.main(
                ["--album", "x", "--mode", "apply", "--crop", "split"],
                wiring=self.wiring(),
            )
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--crop needs --cover or --square", err.getvalue())

    def test_crop_with_square_is_accepted(self) -> None:
        code, out, _err = self.run_art(
            "--mode", "apply", "--dry-run", "--square", "--crop", "split"
        )
        self.assertEqual(code, 0)
        self.assertIn("cover replaced", out)

    def test_changed_list_refused_with_dry_run(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            self.run_art("--mode", "apply", "--dry-run", "--changed-list", "c.txt")
        self.assertEqual(caught.exception.code, 2)

    def test_apply_then_undo_round_trip_through_main(self) -> None:
        before = (self.album / "01.mp3").read_bytes()
        listed = self.album.parent / "changed.txt"
        code, _out, _err = self.run_art(
            "--mode", "apply", "--changed-list", str(listed)
        )
        self.assertEqual(code, 0)
        self.assertNotEqual((self.album / "01.mp3").read_bytes(), before)
        self.assertEqual(
            listed.read_text(encoding="utf-8").strip(), str(self.album / "01.mp3")
        )
        self.assertEqual(self.run_art("--mode", "undo")[0], 0)
        self.assertEqual((self.album / "01.mp3").read_bytes(), before)

    def test_apply_dry_run_changes_nothing(self) -> None:
        before = (self.album / "01.mp3").read_bytes()
        code, out, _err = self.run_art("--mode", "apply", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["dry_run"])
        self.assertEqual((self.album / "01.mp3").read_bytes(), before)

    def test_a_refused_apply_exits_2(self) -> None:
        code, _out, err = self.run_art("--mode", "apply", "--cover", "candidate")
        self.assertEqual(code, 2)
        self.assertIn("find", err)

    def test_a_refused_plan_is_said_on_standard_error(self) -> None:
        missing = str(self.album.parent / "none.png")
        code, _out, err = self.run_art("--mode", "apply", "--cover", missing)
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)

    def test_undo_with_no_run_exits_2(self) -> None:
        code, _out, err = self.run_art("--mode", "undo")
        self.assertEqual(code, 2)
        self.assertIn("no run", err)

    def test_find_with_every_source_off_finds_nothing(self) -> None:
        sources = self.album.parent / "sources.toml"
        sources.write_text(
            "[apple]\nenabled = false\n[cover_art_archive]\nenabled = false\n"
            "[deezer]\nenabled = false\n",
            encoding="utf-8",
            newline="\n",
        )
        sources.chmod(0o600)
        code, out, _err = self.run_art(
            "--mode", "find", "--force", "--sources", str(sources)
        )
        self.assertIn("nothing", out.lower())
        self.assertEqual(code, 0)

    def test_find_reads_sources_beside_explicit_rules(self) -> None:
        folder = self.album.parent / "cfg"
        folder.mkdir()
        (folder / "rules.toml").write_text(
            "[art]\nmin_px = 10\n", encoding="utf-8", newline="\n"
        )
        sources = folder / "sources.toml"
        sources.write_text("[apple]\nenabled = 7\n", encoding="utf-8", newline="\n")
        sources.chmod(0o600)
        code, _out, err = self.run_art(
            "--mode", "find", "--force", "--rules", str(folder / "rules.toml")
        )
        self.assertEqual(code, 2)
        self.assertIn("enabled", err)

    def test_find_without_sources_file_uses_defaults(self) -> None:
        fetch = af.FakeFetch({})
        code, out, _err = self.run_art("--mode", "find", "--force", fetch=fetch)
        self.assertEqual(code, 0)
        self.assertIn("nothing", out.lower())
        self.assertTrue(fetch.calls)

    def test_prune_and_accept_run(self) -> None:
        self.assertEqual(self.run_art("--mode", "apply")[0], 0)
        self.assertEqual(self.run_art("--mode", "undo")[0], 0)
        self.assertEqual(self.run_art("--mode", "prune", "--dry-run")[0], 0)
        code, out, _err = self.run_art("--mode", "prune", "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "prune"))
        code, out, _err = self.run_art("--mode", "accept", "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn(".tagsmith/", out)
        code, out, _err = self.run_art("--mode", "accept", "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "accept"))
        self.assertFalse((self.album / ".tagsmith-art").exists())

    def test_accept_discards_a_pending_proposal(self) -> None:
        proposal = self.album / ".tagsmith-art" / ".proposal"
        proposal.mkdir(parents=True)
        (proposal / "proposal.json").write_text("{}", encoding="utf-8", newline="\n")
        code, out, _err = self.run_art("--mode", "accept")
        self.assertEqual(code, 0)
        self.assertIn("discarded the pending proposal", out)

    def test_help_shows_defaults_and_prerequisites(self) -> None:
        text = art.build_parser("art").format_help()
        self.assertIn("jpegtran", text)
        self.assertIn("(default: scan)", text)
        self.assertNotIn("(default: None)", text)

    def test_default_prog_comes_from_argv(self) -> None:
        with mock.patch.object(sys, "argv", ["art.py"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                art.main(["--help"])
        self.assertIn("usage: art.py", out.getvalue())

    def test_main_builds_real_wiring_by_default(self) -> None:
        out = io.StringIO()
        env = {**os.environ, **self.environ}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = art.main(["--album", str(self.album), "--mode", "scan"])
        self.assertEqual(code, 0)

    def test_interrupt_exits_130(self) -> None:
        with mock.patch.object(ta_modes, "dispatch", side_effect=KeyboardInterrupt):
            code, _out, err = self.run_art("--mode", "scan")
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err)

    def test_lost_report_exits_3(self) -> None:
        class Gone(io.StringIO):
            def write(self, _text: str) -> int:
                raise OSError("closed")

        with (
            mock.patch.object(sys, "stdout", Gone()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = art.main(
                ["--album", str(self.album), "--mode", "scan"],
                wiring=self.wiring(),
            )
        self.assertEqual(code, 3)

    def test_config_error_exits_2(self) -> None:
        bad = self.album.parent / "rules.toml"
        bad.write_text("[art]\nmin_px = -1\n", encoding="utf-8", newline="\n")
        code, _out, err = self.run_art("--mode", "scan", "--rules", str(bad))
        self.assertEqual(code, 2)
        self.assertIn("min_px", err)

    def test_no_tracks_exits_2(self) -> None:
        empty = self.album.parent / "Empty"
        empty.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = art.main(
                ["--album", str(empty), "--mode", "scan"], wiring=self.wiring()
            )
        self.assertEqual(code, 2)


class SubprocessTest(art_cli_case.CliCase):
    def _run_script(self, *argv: str) -> tuple[int, str, str]:
        env = {**os.environ, **self.environ}
        done = bounded_run.run_bounded(
            [
                sys.executable,
                str(_TOOL_ROOT / "art.py"),
                "--album",
                str(self.album),
                *argv,
            ],
            timeout=_TIMEOUT_S,
            env=env,
        )
        return done.returncode, done.stdout, done.stderr

    def test_subprocess_scan_runs_offline(self) -> None:
        code, out, err = self._run_script("--mode", "scan", "--json")
        self.assertEqual(code, 0, err)
        self.assertIn('"findings"', out)

    def test_subprocess_apply_then_undo(self) -> None:
        before = (self.album / "01.mp3").read_bytes()
        for mode in ("apply", "undo"):
            code, _out, err = self._run_script("--mode", mode)
            self.assertEqual(code, 0, err)
        self.assertEqual((self.album / "01.mp3").read_bytes(), before)

    def test_subprocess_misplaced_option_exits_2(self) -> None:
        code, _out, err = self._run_script("--mode", "scan", "--square")
        self.assertEqual(code, 2)
        self.assertIn("--square is only valid with --mode apply", err)


def load_tests(
    loader: unittest.TestLoader, standard: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Return this module's own tests plus every module under `tests/`."""
    suite_dir = _TOOL_ROOT / "tests"
    standard.addTests(
        loader.discover(
            str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
        )
    )
    return standard


if __name__ == "__main__":
    unittest.main()
