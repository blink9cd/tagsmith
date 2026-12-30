"""Tests for `art_sweep.py`: options per mode, dispatch, exit codes, and `--help`."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import shutil
import sys
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_TOOL_ROOT = _HERE.parent
sys.path[:0] = [str(_TOOL_ROOT), str(_HERE)]

import tas_fixtures as fx  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through tas_fixtures
import art_sweep  # noqa: E402 - import follows the sys.path bootstrap above
import ak_exit  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ak_sweep_base  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ak_sweep_child  # noqa: E402 - on sys.path through art_sweep's bootstrap
import bounded_run  # noqa: E402 - on sys.path through art_sweep's bootstrap
import run_lock  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ta_apply  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ta_http  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ta_plan  # noqa: E402 - on sys.path through art_sweep's bootstrap
import tas_ledger  # noqa: E402 - on sys.path through art_sweep's bootstrap
import ts_sweep_run  # noqa: E402 - on sys.path through art_sweep's bootstrap
from ta_find import FindWiring  # noqa: E402 - on sys.path through art_sweep
from ta_layout import ART_RUN_FOLDER  # noqa: E402 - on sys.path through art_sweep
from ta_rules import ArtRules  # noqa: E402 - on sys.path through art_sweep

_NOW = datetime(2026, 12, 14, tzinfo=UTC)
_TIMEOUT_S = 120.0
_DEEZER_ONLY = (
    "[apple]\nenabled = false\n[cover_art_archive]\nenabled = false\n"
    "[deezer]\nenabled = true\n"
)


class CliCase(fx.LibraryCase):
    """A library, redirected config (ruling P8), a rules file, and the wiring."""

    def setUp(self) -> None:
        """Build one dirty album, one bare album, and the rules and sources files."""
        super().setUp()
        fx.dirty_album(self.library, "Band", "Dirty")
        fx.bare_album(self.library, "Band", "Bare")
        self.rules = self.root / "rules.toml"
        self.rules.write_text("[art]\nmin_px = 16\n", encoding="utf-8", newline="\n")
        self.sources = self.root / "sources.toml"
        self.sources.write_text(_DEEZER_ONLY, encoding="utf-8", newline="\n")
        self.sources.chmod(0o600)
        self.argvs: list[list[str]] = []
        self.fetch = af.FakeFetch(
            {"https://api.deezer.com/": json.dumps({"data": []}).encode()}
        )

    def child(
        self, argv: Sequence[str], _timeout: float, /, *, env: object = None
    ) -> ak_sweep_child.ChildResult:
        """A fake child that records its command line and succeeds."""
        self.argvs.append(list(argv))
        return ak_sweep_child.ChildResult(exit_code=ak_exit.EXIT_OK)

    def wiring(self) -> art_sweep.Wiring:
        """Fake child, fake network, no sleeping, a fixed clock."""
        return art_sweep.Wiring(
            apply=ts_sweep_run.SweepWiring(
                run_child=self.child,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ=self.env,
            ),
            find=FindWiring(
                fetch=self.fetch,
                run=lambda *_a: b"",
                which=lambda _n: None,
                acquire_lock=run_lock.acquire,
                now=lambda: _NOW,
                version="0.0.0",
            ),
            sleep=lambda _s: None,
            clock=lambda: 0.0,
        )

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        """Run `art_sweep.main` on the library with *argv*: exit code, stdout, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art_sweep.main(
                ["--library", str(self.library), *argv], wiring=self.wiring()
            )
        return code, out.getvalue(), err.getvalue()


class ModesTest(CliCase):
    def test_scan_reports_and_exits_0(self) -> None:
        code, out, _err = self.run_cli("--mode", "scan", "--rules", str(self.rules))
        self.assertEqual(code, 0)
        self.assertIn("sidecar_missing", out)

    def test_scan_is_the_default_mode_and_json_parses(self) -> None:
        code, out, _err = self.run_cli("--rules", str(self.rules), "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "scan"))

    def test_scan_exits_1_when_an_album_could_not_be_read(self) -> None:
        (self.library / "Band" / "Empty").mkdir()
        code, _out, _err = self.run_cli("--rules", str(self.rules))
        self.assertEqual(code, ak_exit.EXIT_TRACK_ERRORS)

    def test_find_prints_the_albums_awaiting_confirmation(self) -> None:
        deezer = {
            "title": "Bare",
            "artist": {"name": "Band"},
            "cover_xl": "https://img.example/b.jpg",
            "nb_tracks": 1,
        }
        self.fetch = af.FakeFetch(
            {
                "https://api.deezer.com/": json.dumps({"data": [deezer]}).encode(),
                "https://img.example/b.jpg": af.jpeg_bytes(32, 32),
            }
        )
        code, out, _err = self.run_cli(
            "--mode", "find", "--rules", str(self.rules), "--sources", str(self.sources)
        )
        self.assertEqual(code, 0)
        self.assertIn("Band/Bare", out)
        self.assertNotIn("Band/Dirty", out.split("awaiting")[-1])

    def test_find_exits_1_when_an_album_failed(self) -> None:
        (self.library / "Band" / "Empty").mkdir()
        code, out, _err = self.run_cli(
            "--mode", "find", "--rules", str(self.rules), "--sources", str(self.sources)
        )
        self.assertEqual(code, ak_exit.EXIT_TRACK_ERRORS)
        self.assertIn("Band/Empty", out)

    def test_find_json_and_sources_beside_explicit_rules(self) -> None:
        folder = self.root / "beside"
        folder.mkdir()
        (folder / "rules.toml").write_text(
            "[art]\nmin_px = 16\n", encoding="utf-8", newline="\n"
        )
        (folder / "sources.toml").write_text(
            _DEEZER_ONLY, encoding="utf-8", newline="\n"
        )
        (folder / "sources.toml").chmod(0o600)
        code, out, _err = self.run_cli(
            "--mode", "find", "--rules", str(folder / "rules.toml"), "--json"
        )
        self.assertEqual((code, json.loads(out)["mode"]), (0, "find"))
        self.assertTrue(self.fetch.calls)

    def test_find_without_any_sources_file_uses_the_defaults(self) -> None:
        self.run_cli("--mode", "find", "--rules", str(self.rules))
        self.assertTrue(self.fetch.calls)

    def test_find_with_every_source_off_asks_nobody(self) -> None:
        self.sources.write_text(
            "[apple]\nenabled = false\n[cover_art_archive]\nenabled = false\n"
            "[deezer]\nenabled = false\n",
            encoding="utf-8",
            newline="\n",
        )
        code, _out, _err = self.run_cli(
            "--mode", "find", "--rules", str(self.rules), "--sources", str(self.sources)
        )
        self.assertEqual((code, self.fetch.calls), (0, []))

    def test_apply_runs_one_child_per_album_with_something_to_fix(self) -> None:
        code, out, _err = self.run_cli("--mode", "apply", "--rules", str(self.rules))
        self.assertEqual(code, 0)
        self.assertEqual([Path(a[3]).name for a in self.argvs], ["Dirty"])
        self.assertIn("Band/Dirty", out)

    def test_apply_json_dry_run_and_restart(self) -> None:
        code, out, _err = self.run_cli(
            "--mode", "apply", "--dry-run", "--restart", "--json", "--limit", "1"
        )
        payload = json.loads(out)
        self.assertEqual(
            (code, payload["dry_run"], len(payload["visited"])), (0, True, 1)
        )

    def test_apply_exits_1_when_a_child_fails(self) -> None:
        def failing(
            argv: Sequence[str], _t: float, /, *, env: object = None
        ) -> ak_sweep_child.ChildResult:
            return ak_sweep_child.ChildResult(exit_code=ak_exit.EXIT_CANNOT_RUN)

        wiring = self.wiring()
        wiring = art_sweep.Wiring(
            apply=ts_sweep_run.SweepWiring(
                run_child=failing,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ=self.env,
            ),
            find=wiring.find,
            sleep=wiring.sleep,
            clock=wiring.clock,
        )
        with contextlib.redirect_stdout(io.StringIO()):
            code = art_sweep.main(
                [
                    "--library",
                    str(self.library),
                    "--mode",
                    "apply",
                    "--rules",
                    str(self.rules),
                ],
                wiring=wiring,
            )
        self.assertEqual(code, ak_exit.EXIT_TRACK_ERRORS)

    def test_apply_changed_list_is_written(self) -> None:
        listed = self.root / "changed.txt"
        code, _out, _err = self.run_cli(
            "--mode", "apply", "--rules", str(self.rules), "--changed-list", str(listed)
        )
        self.assertEqual(code, 0)
        self.assertTrue(listed.exists())

    def test_a_changed_list_that_could_not_be_written_exits_3(self) -> None:
        real = art_sweep.tas_apply.run_apply_sweep

        def lost_list(*args: object, **kwargs: object) -> object:
            report = real(*args, **kwargs)  # type: ignore[arg-type]
            return dataclasses.replace(report, changed_list_error="disk full")

        with mock.patch.object(art_sweep.tas_apply, "run_apply_sweep", lost_list):
            code, _out, err = self.run_cli(
                "--mode", "apply", "--rules", str(self.rules), "--dry-run"
            )
        self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)
        self.assertIn("disk full", err)

    def test_a_held_sweep_lock_exits_2(self) -> None:
        ledger = tas_ledger.ledger_path(self.library, self.env)
        with ak_sweep_base.held(ak_sweep_base.lock_path(ledger)):
            code, _out, err = self.run_cli(
                "--mode", "apply", "--rules", str(self.rules)
            )
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("another sweep", err)

    def test_a_bad_rules_file_exits_2(self) -> None:
        self.rules.write_text("[art]\nmin_px = -1\n", encoding="utf-8", newline="\n")
        code, _out, err = self.run_cli("--mode", "scan", "--rules", str(self.rules))
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("min_px", err)

    def test_ctrl_c_exits_130(self) -> None:
        with mock.patch.object(art_sweep, "_dispatch", side_effect=KeyboardInterrupt):
            code, _out, err = self.run_cli("--mode", "scan")
        self.assertEqual(code, ak_exit.EXIT_INTERRUPTED)
        self.assertIn("interrupted", err)

    def test_an_interrupted_find_sweep_exits_130(self) -> None:
        with mock.patch.object(
            art_sweep.tas_find.ta_find, "find_album", side_effect=KeyboardInterrupt
        ):
            code, _out, err = self.run_cli(
                "--mode",
                "find",
                "--rules",
                str(self.rules),
                "--sources",
                str(self.sources),
            )
        self.assertEqual(code, ak_exit.EXIT_INTERRUPTED)
        self.assertIn("interrupted", err)

    def test_an_unwritable_find_ledger_exits_3(self) -> None:
        with mock.patch.object(
            art_sweep.tas_find.ts_sweep_ledger,
            "append_record",
            side_effect=OSError("x"),
        ):
            code, _out, _err = self.run_cli(
                "--mode",
                "find",
                "--rules",
                str(self.rules),
                "--sources",
                str(self.sources),
            )
        self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)

    def test_a_lost_report_exits_3(self) -> None:
        class Gone(io.StringIO):
            def write(self, _text: str) -> int:
                raise OSError("closed")

        with (
            mock.patch.object(sys, "stdout", Gone()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = art_sweep.main(
                ["--library", str(self.library), "--rules", str(self.rules)],
                wiring=self.wiring(),
            )
        self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)

    def test_an_unlistable_library_exits_2(self) -> None:
        code, _out, _err = self.run_cli_on(self.root / "missing", "--mode", "scan")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)

    def _make_art_run(self) -> Path:
        album = self.library / "Band" / "Dirty"
        seams = ta_apply.ApplyWiring(
            run_lock.acquire, lambda: _NOW, lambda *_a: b"", lambda _n: None
        )
        ta_apply.apply_album_art(
            album, ArtRules(min_px=16), ta_plan.ApplyOptions(), seams, dry_run=False
        )
        return album

    def test_accept_dry_run_json_and_real_accept_exit_0(self) -> None:
        album = self._make_art_run()
        code, out, _err = self.run_cli("--mode", "accept", "--dry-run", "--json")
        payload = json.loads(out)
        self.assertEqual(
            (code, payload["mode"], payload["dry_run"]), (0, "accept", True)
        )
        self.assertTrue((album / ART_RUN_FOLDER).is_dir())
        code, out, _err = self.run_cli("--mode", "accept")
        self.assertEqual(code, 0)
        self.assertIn("cleared 1", out)
        self.assertFalse((album / ART_RUN_FOLDER).exists())

    def test_accept_exits_1_on_refusal_and_2_when_lock_held(self) -> None:
        album = self._make_art_run()
        (album / ART_RUN_FOLDER / "stray.txt").write_text(
            "x", encoding="utf-8", newline="\n"
        )
        code, _out, _err = self.run_cli("--mode", "accept")
        self.assertEqual(code, ak_exit.EXIT_TRACK_ERRORS)
        ledger = tas_ledger.ledger_path(self.library, self.env)
        with ak_sweep_base.held(ak_sweep_base.lock_path(ledger)):
            code, _out, err = self.run_cli("--mode", "accept")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("another sweep", err)

    def run_cli_on(self, library: Path, *argv: str) -> tuple[int, str, str]:
        """Run the CLI on *library*."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art_sweep.main(
                ["--library", str(library), *argv], wiring=self.wiring()
            )
        return code, out.getvalue(), err.getvalue()


class OptionsTest(CliCase):
    def test_misplaced_options_are_refused_with_exit_2(self) -> None:
        cases = (
            ("--mode", "scan", "--sources", "s.toml"),
            ("--mode", "apply", "--sources", "s.toml"),
            ("--mode", "scan", "--dry-run"),
            ("--mode", "find", "--dry-run"),
            ("--mode", "scan", "--limit", "1"),
            ("--mode", "scan", "--pause-seconds", "1"),
            ("--mode", "scan", "--stop-after", "1"),
            ("--mode", "scan", "--restart"),
            ("--mode", "scan", "--changed-list", "c.txt"),
            ("--mode", "find", "--changed-list", "c.txt"),
            ("--mode", "apply", "--dry-run", "--changed-list", "c.txt"),
            ("--mode", "accept", "--rules", "r.toml"),
            ("--mode", "accept", "--sources", "s.toml"),
            ("--mode", "accept", "--limit", "1"),
            ("--mode", "accept", "--pause-seconds", "1"),
            ("--mode", "accept", "--stop-after", "1"),
            ("--mode", "accept", "--restart"),
            ("--mode", "accept", "--changed-list", "c.txt"),
            ("--mode", "scan", "--cover", "candidate"),
        )
        for argv in cases:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                self.run_cli(*argv)
            self.assertEqual(caught.exception.code, 2)

    def test_a_misplaced_option_names_the_modes_that_take_it(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            art_sweep.main(
                ["--library", "x", "--mode", "scan", "--sources", "s"],
                wiring=self.wiring(),
            )
        self.assertIn("--sources is only valid with --mode find", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            art_sweep.main(
                ["--library", "x", "--mode", "accept", "--rules", "r.toml"],
                wiring=self.wiring(),
            )
        self.assertIn(
            "--rules is only valid with --mode scan, find, or apply", err.getvalue()
        )

    def test_limit_pause_and_stop_after_are_taken_by_find_and_apply(self) -> None:
        for mode in ("find", "apply"):
            code, _out, _err = self.run_cli(
                "--mode",
                mode,
                "--rules",
                str(self.rules),
                "--limit",
                "1",
                "--pause-seconds",
                "0.5",
                "--stop-after",
                "2",
                "--restart",
            )
            self.assertIn(code, (0, 1), mode)

    def test_help_shows_defaults_prerequisites_and_workflow(self) -> None:
        text = art_sweep.build_parser("art-sweep").format_help()
        self.assertIn("jpegtran", text)
        self.assertIn("sources.toml", text)
        self.assertIn("(default: scan)", text)
        self.assertNotIn("(default: None)", text)
        self.assertIn("accept", text.split("--mode")[1].split("--rules")[0])

    def test_default_prog_comes_from_argv(self) -> None:
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["art_sweep.py"]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit),
        ):
            art_sweep.main(["--help"])
        self.assertIn("usage: art_sweep.py", out.getvalue())

    def test_main_builds_real_wiring_by_default(self) -> None:
        env = {**os.environ, **self.env}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = art_sweep.main(
                ["--library", str(self.library), "--rules", str(self.rules)]
            )
        self.assertEqual(code, 0)

    def test_the_real_wiring_names_the_real_seams(self) -> None:
        wiring = art_sweep.real_wiring()
        self.assertIs(wiring.find.which, shutil.which)
        self.assertIs(wiring.find.fetch, ta_http.real_fetch)


class SubprocessTest(CliCase):
    def _run_script(self, *argv: str) -> tuple[int, str, str]:
        env = {**os.environ, **self.env}
        done = bounded_run.run_bounded(
            [
                sys.executable,
                str(_TOOL_ROOT / "art_sweep.py"),
                "--library",
                str(self.library),
                *argv,
            ],
            timeout=_TIMEOUT_S,
            env=env,
        )
        return done.returncode, done.stdout, done.stderr

    def test_subprocess_scan_runs_offline(self) -> None:
        code, out, err = self._run_script(
            "--mode", "scan", "--rules", str(self.rules), "--json"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["mode"], "scan")

    def test_subprocess_misplaced_option_exits_2(self) -> None:
        code, _out, err = self._run_script("--mode", "scan", "--sources", "s")
        self.assertEqual(code, 2)
        self.assertIn("--sources is only valid with --mode find", err)

    def test_subprocess_accept_dry_run_json(self) -> None:
        code, out, err = self._run_script("--mode", "accept", "--dry-run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["mode"], "accept")


if __name__ == "__main__":
    unittest.main()
