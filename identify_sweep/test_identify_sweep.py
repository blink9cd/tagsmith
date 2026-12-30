"""CLI tests for `identify_sweep.py` and loader folding for `tests/test_*.py`."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_TOOL_ROOT = Path(__file__).resolve().parent
_ALBUM_TESTS = _TOOL_ROOT.parent / "album" / "tests"
for _path in (str(_TOOL_ROOT), str(_TOOL_ROOT / "src"), str(_ALBUM_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import identify_sweep  # noqa: E402 - import follows sys.path bootstrap
import bounded_run  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_proposal  # noqa: E402

_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_MBID = "11111111-1111-1111-1111-111111111111"
_REC = "99999999-9999-9999-9999-999999999999"


def _mb_release_bytes() -> bytes:
    return json.dumps(
        {
            "id": _MBID,
            "title": "Demo Album",
            "date": "2024-02-03",
            "country": "US",
            "status": "Official",
            "artist-credit": [
                {
                    "name": "Demo Artist",
                    "artist": {
                        "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
                        "name": "Demo Artist",
                        "sort-name": "Artist, Demo",
                    },
                }
            ],
            "release-group": {
                "id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "primary-type": "Album",
                "secondary-types": [],
            },
            "genres": [{"name": "rock", "count": 3}],
            "media": [
                {
                    "position": 1,
                    "format": "CD",
                    "tracks": [
                        {
                            "position": 1,
                            "id": "22222222-2222-2222-2222-222222222222",
                            "title": "Opening Track",
                            "length": 180000,
                            "recording": {
                                "id": _REC,
                                "title": "Opening Track",
                                "length": 180000,
                            },
                            "artist-credit": [
                                {
                                    "name": "Demo Artist",
                                    "artist": {
                                        "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
                                        "name": "Demo Artist",
                                        "sort-name": "Artist, Demo",
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")


class IdentifySweepCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.library = self.root / "Music"
        self.library.mkdir()
        self.xdg = self.root / "cfg"
        self.xdg.mkdir()
        self.album = self.library / "Demo Artist" / "Demo Album"
        self.track = mf.write_mp3(
            self.album / "01.mp3",
            {
                "TIT2": "Old Title",
                "TPE1": "Demo Artist",
                "TALB": "Demo Album",
                "TRCK": "1",
            },
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wiring(
        self,
        *,
        fetch_fn: object | None = None,
        clock: object | None = None,
        sleep: object | None = None,
    ) -> identify_sweep.Wiring:
        return identify_sweep.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ={
                "HOME": str(self.root),
                "XDG_CONFIG_HOME": str(self.xdg),
                "XDG_STATE_HOME": str(self.root / "state"),
            },
            version="0.1.0",
            sleep=sleep or (lambda _s: None),  # type: ignore[arg-type]
            clock=clock or (lambda: 0.0),  # type: ignore[arg-type]
            fetch_fn=fetch_fn,  # type: ignore[arg-type]
            albumsmith_secrets_path=self.root / "no-secrets.toml",
        )

    def _run(self, *argv: str, fetch_fn: object | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = identify_sweep.main(
                ["--library", str(self.library), *argv],
                wiring=self._wiring(fetch_fn=fetch_fn),
                prog="tagsmith identify-sweep",
            )
        return code, out.getvalue(), err.getvalue()

    def test_scan_find_apply_accept_end_to_end(self) -> None:
        # scan reports 1 album missing MBIDs
        code, out, _err = self._run("--mode", "scan", "--json")
        self.assertEqual(code, 0)
        scan_doc = json.loads(out)
        self.assertEqual(scan_doc["mode"], "scan")
        self.assertEqual(scan_doc["missing_mbid_count"], 1)

        # find uses sources.toml (mode 0600) and saves proposal
        sources = self.root / "sources.toml"
        sources.write_text("", encoding="utf-8", newline="\n")
        sources.chmod(0o600)

        def fake_fetch(url: str, _t: float, _h: object) -> bytes:
            if "/ws/2/release?" in url:
                return json.dumps({"releases": [{"id": _MBID}]}).encode("utf-8")
            return _mb_release_bytes()

        code, out, _err = self._run(
            "--mode",
            "find",
            "--sources",
            str(sources),
            "--json",
            fetch_fn=fake_fetch,
        )
        self.assertEqual(code, 0)
        find_doc = json.loads(out)
        self.assertEqual(find_doc["proposed"], 1)
        self.assertTrue(ti_proposal.proposal_dir(self.album).is_dir())

        # apply without opt-in exits 2
        code, _out, err = self._run("--mode", "apply")
        self.assertEqual(code, 2)
        self.assertIn("auto_apply", err)

        # Force proposal auto_pick_mbid so apply picks it up offline
        prop = ti_proposal.load_proposal(self.album)
        assert prop is not None
        import dataclasses

        ti_proposal.save_proposal(
            self.album, dataclasses.replace(prop, auto_pick_mbid=_MBID)
        )

        # apply with --auto-apply --dry-run exits 0 without modifying disk
        before = self.track.read_bytes()
        code, out, _err = self._run(
            "--mode", "apply", "--auto-apply", "--dry-run", "--json"
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["dry_run"])
        self.assertEqual(self.track.read_bytes(), before)

        # apply with --auto-apply updates tags offline
        changed_file = self.root / "changed.txt"
        code, out, _err = self._run(
            "--mode",
            "apply",
            "--auto-apply",
            "--changed-list",
            str(changed_file),
            "--json",
        )
        self.assertEqual(code, 0)
        self.assertNotEqual(self.track.read_bytes(), before)
        self.assertEqual(
            changed_file.read_text(encoding="utf-8").strip(),
            str(self.track.resolve()),
        )

        # accept --dry-run keeps .tagsmith-identify/, accept removes it
        code, out, _err = self._run("--mode", "accept", "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue((self.album / ".tagsmith-identify").is_dir())

        code, out, _err = self._run("--mode", "accept", "--json")
        self.assertEqual(code, 0)
        accept_doc = json.loads(out)
        self.assertEqual(accept_doc["mode"], "accept")
        self.assertEqual(accept_doc["cleared"], 1)
        self.assertFalse((self.album / ".tagsmith-identify").exists())

    def test_misplaced_and_conflicting_options_exit_2(self) -> None:
        cases = (
            ("--mode", "scan", "--sources", "s.toml"),
            ("--mode", "scan", "--auto-apply"),
            ("--mode", "find", "--auto-apply"),
            ("--mode", "scan", "--force"),
            ("--mode", "apply", "--force"),
            ("--mode", "scan", "--dry-run"),
            ("--mode", "scan", "--limit", "1"),
            ("--mode", "scan", "--pause-seconds", "1.0"),
            ("--mode", "scan", "--stop-after", "1"),
            ("--mode", "scan", "--restart"),
            ("--mode", "find", "--changed-list", "c.txt"),
            ("--mode", "apply", "--dry-run", "--changed-list", "c.txt"),
            ("--mode", "accept", "--rules", "r.toml"),
        )
        for argv in cases:
            with (
                self.subTest(argv=argv),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as caught,
            ):
                self._run(*argv)
            self.assertEqual(caught.exception.code, 2)

    def test_interrupt_and_lost_report_exit_codes(self) -> None:
        with mock.patch.object(
            identify_sweep, "_dispatch", side_effect=KeyboardInterrupt
        ):
            code, _out, err = self._run("--mode", "scan")
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err)

        class Gone(io.StringIO):
            def write(self, _text: str) -> int:
                raise OSError("closed")

        with (
            mock.patch.object(sys, "stdout", Gone()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = identify_sweep.main(
                ["--library", str(self.library), "--mode", "scan"],
                wiring=self._wiring(),
            )
        self.assertEqual(code, 3)

    def test_subprocess_scan_and_help(self) -> None:
        done = bounded_run.run_bounded(
            [
                sys.executable,
                str(_TOOL_ROOT / "identify_sweep.py"),
                "--library",
                str(self.library),
                "--mode",
                "scan",
                "--json",
            ],
            timeout=60.0,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["mode"], "scan")

        help_text = identify_sweep.build_parser("identify-sweep").format_help()
        self.assertIn("(default: scan)", help_text)
        self.assertNotIn("(default: None)", help_text)

    def test_real_wiring_and_stop_exit_codes(self) -> None:
        import tis_accept
        import tis_apply
        from ak_sweep_run import StopReason

        self.assertTrue(identify_sweep.real_wiring().version)
        self.assertIsNotNone(tis_accept.real_accept_wiring().acquire_lock)

        ledger = self.root / "ledger.jsonl"
        ledger_rep = tis_apply.ApplySweepReport(
            self.library,
            False,
            "d",
            ledger,
            0,
            0,
            0,
            0,
            0,
            (),
            (),
            0,
            StopReason.LEDGER,
            (),
        )
        self.assertEqual(identify_sweep._stop_exit(ledger_rep, "p"), 3)
        int_rep = tis_apply.ApplySweepReport(
            self.library,
            False,
            "d",
            ledger,
            0,
            0,
            0,
            0,
            0,
            (),
            (),
            0,
            StopReason.INTERRUPTED,
            (),
        )
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(identify_sweep._stop_exit(int_rep, "p"), 130)
        self.assertIn("interrupted", err.getvalue())

        cl_err_rep = tis_apply.ApplySweepReport(
            self.library,
            False,
            "d",
            ledger,
            0,
            0,
            0,
            0,
            0,
            (),
            (),
            0,
            StopReason.FINISHED,
            (),
            changed_list_error="cannot write",
        )
        with mock.patch.object(tis_apply, "run_apply_sweep", return_value=cl_err_rep):
            code, _out, err_text = self._run("--mode", "apply", "--auto-apply")
        self.assertEqual(code, 3)
        self.assertIn("cannot write", err_text)


def load_tests(
    loader: unittest.TestLoader, standard: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold every `tests/test_*.py` module into this suite for `check_all`."""
    suite_dir = _TOOL_ROOT / "tests"
    standard.addTests(
        loader.discover(
            str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
        )
    )
    return standard


if __name__ == "__main__":
    unittest.main()
