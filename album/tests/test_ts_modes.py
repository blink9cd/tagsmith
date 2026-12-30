"""End-to-end and unit tests for `ts_run`, `ts_report`, `ts_modes`, and `album` CLI."""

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

from mutagen.id3 import ID3, PRIV, TCOM, TDRC, TENC, TIT2, TYER

_HERE = Path(__file__).resolve().parent
_ALBUM_DIR = _HERE.parent
sys.path[:0] = [str(_ALBUM_DIR), str(_ALBUM_DIR / "src")]

import album as album_cli  # noqa: E402 - import follows path bootstrap
import ak_exit  # noqa: E402 - import follows path bootstrap
import run_lock  # noqa: E402 - import follows path bootstrap
import ts_apply as ta  # noqa: E402 - import follows path bootstrap
import ts_layout as tl  # noqa: E402 - import follows path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows path bootstrap
import ts_modes as tmod  # noqa: E402 - import follows path bootstrap
import ts_records as tr  # noqa: E402 - import follows path bootstrap
import ts_report as trep  # noqa: E402 - import follows path bootstrap
import ts_run as trun  # noqa: E402 - import follows path bootstrap
import ts_undo as tu  # noqa: E402 - import follows path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Fixed UTC timestamp for deterministic run IDs in tests.
_NOW = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)


def _write_mp3(path: Path, frames: list[object]) -> bytes:
    """Write a synthetic MP3 with *frames* and return its raw bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_AUDIO_FRAME)
    id3 = ID3()
    for frame in frames:
        id3.add(frame)
    id3.save(path, v2_version=3)
    return path.read_bytes()


def _write_rules(path: Path) -> Path:
    """Write a sample `rules.toml` that removes `TENC`/`PRIV:*` and folds chars."""
    path.write_text(
        'schema = 1\n[fields]\nremove = ["TENC", "PRIV:*"]\n'
        '[characters]\npreset = "keys_only"\n',
        encoding="utf-8",
        newline="\n",
    )
    return path


def _run_cli(
    argv: list[str], *, wiring: tmod.Wiring | None = None
) -> tuple[int, str, str]:
    """Invoke `album_cli.main` capturing stdout and stderr."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = album_cli.main(argv, wiring=wiring)
    return code, out.getvalue(), err.getvalue()


class EndToEndModesTest(unittest.TestCase):
    """End-to-end scan -> apply --dry-run -> apply -> undo -> prune -> accept."""

    def test_full_lifecycle_and_json_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            state = root / "state"
            rules = _write_rules(root / "rules.toml")
            changed_list = root / "changed.txt"
            undo_list = root / "undone.txt"

            t1 = album / "01.mp3"
            t2 = album / "02.mp3"
            orig1 = _write_mp3(
                t1,
                [
                    TIT2(encoding=3, text=["H\u2082O \u2013 Cafe\u0301"]),
                    TENC(encoding=3, text=["Enc"]),
                    PRIV(owner="bad", data=b"123"),
                ],
            )
            orig2 = _write_mp3(t2, [TIT2(encoding=3, text=["Clean"])])
            wiring = tmod.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _NOW,
                environ={"XDG_STATE_HOME": str(state)},
            )

            base = ["--album", str(album)]
            rflag = ["--rules", str(rules)]

            # 1. scan (text + json)
            code, out, _ = _run_cli([*base, "--mode", "scan", *rflag], wiring=wiring)
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("01.mp3", out)
            code, jout, _ = _run_cli(
                [*base, "--mode", "scan", *rflag, "--json"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            scan_data = json.loads(jout)
            self.assertEqual(scan_data["dirty_tracks"], 1)
            self.assertEqual(scan_data["clean_tracks"], 1)

            # 2. apply --dry-run writes nothing
            code, out, _ = _run_cli(
                [*base, "--mode", "apply", *rflag, "--dry-run"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("dry run", out)
            self.assertIn("would change", out)
            self.assertNotIn("would changed", out)
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())
            self.assertEqual(t1.read_bytes(), orig1)

            # 3. apply --changed-list mutates and emits backup line
            code, out, _ = _run_cli(
                [*base, "--mode", "apply", *rflag, "--changed-list", str(changed_list)],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("backup: .tagsmith/20260201T100000Z/", out)
            self.assertNotEqual(t1.read_bytes(), orig1)
            self.assertEqual(t2.read_bytes(), orig2)
            self.assertEqual(
                changed_list.read_text(encoding="utf-8").splitlines(),
                [str(t1.resolve())],
            )

            # 4. apply again on now-clean album is a no-op (no new run folder)
            code, jout, _ = _run_cli(
                [*base, "--mode", "apply", *rflag, "--json"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIsNone(json.loads(jout)["run_id"])

            # 5. undo restores byte-for-byte identical MP3 and writes --changed-list
            code, out, _ = _run_cli(
                [
                    "--album",
                    str(album),
                    "--mode",
                    "undo",
                    "--changed-list",
                    str(undo_list),
                ],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(t1.read_bytes(), orig1)
            self.assertEqual(
                undo_list.read_text(encoding="utf-8").splitlines(),
                [str(t1.resolve())],
            )

            # 6. undo --json
            code, jout, _ = _run_cli(
                ["--album", str(album), "--mode", "undo", "--json"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(json.loads(jout)["run_id"], "20260201T100000Z")

            # 7. prune --dry-run (text + json)
            code, pout, _ = _run_cli(
                ["--album", str(album), "--mode", "prune", "--dry-run"],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("would remove 1", pout)
            code, jout, _ = _run_cli(
                ["--album", str(album), "--mode", "prune", "--dry-run", "--json"],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(json.loads(jout)["removed"], 1)

            # 8. accept --dry-run (text) then accept --json
            code, aout, _ = _run_cli(
                ["--album", str(album), "--mode", "accept", "--dry-run"],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("would archive", aout)
            code, jout, _ = _run_cli(
                ["--album", str(album), "--mode", "accept", "--json"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            acc = json.loads(jout)
            self.assertTrue(acc["found"])
            self.assertFalse(acc["refused"])
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())

            # 9. prune on album with no run folder (text)
            code, out, _ = _run_cli(
                ["--album", str(album), "--mode", "prune"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("no runs", out)

            # 10. accept on album with no run folder (text)
            code, out, _ = _run_cli(
                ["--album", str(album), "--mode", "accept"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("no run folder", out)


class CliOptionValidationAndErrorsTest(unittest.TestCase):
    """CLI option checks, --help contract, and error exit codes."""

    def test_help_shows_auto_derived_defaults_prereqs_and_no_tag_refresh(self) -> None:
        help_text = album_cli.build_parser("album.py").format_help()
        self.assertIn("(default: scan)", help_text)
        self.assertNotIn("(default: None)", help_text)
        self.assertIn("Prerequisites:", help_text)
        self.assertNotIn("tag_refresh", help_text)
        self.assertNotIn("Music.app", help_text)

    def test_misplaced_options_exit_2(self) -> None:
        bad_cases = [
            ["--album", "/tmp/x", "--mode", "scan", "--run-id", "20260101T000000Z"],
            ["--album", "/tmp/x", "--mode", "scan", "--dry-run"],
            ["--album", "/tmp/x", "--mode", "undo", "--rules", "/tmp/r.toml"],
            ["--album", "/tmp/x", "--mode", "prune", "--track", "/tmp/a.mp3"],
            ["--album", "/tmp/x", "--mode", "scan", "--changed-list", "/tmp/c.txt"],
            [
                "--album",
                "/tmp/x",
                "--mode",
                "apply",
                "--dry-run",
                "--changed-list",
                "/tmp/c.txt",
            ],
        ]
        for argv in bad_cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with (
                    contextlib.redirect_stderr(err),
                    self.assertRaises(SystemExit) as raised,
                ):
                    album_cli.main(argv)
                self.assertEqual(raised.exception.code, ak_exit.EXIT_CANNOT_RUN)

    def test_missing_album_exits_2_and_keyboard_interrupt_exits_130(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = _run_cli(
                ["--album", str(Path(tmp) / "missing"), "--mode", "scan"]
            )
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            self.assertIn("not a directory", err)

            with mock.patch.object(tmod, "dispatch", side_effect=KeyboardInterrupt()):
                code2, _, err2 = _run_cli(["--album", tmp, "--mode", "scan"])
            self.assertEqual(code2, ak_exit.EXIT_INTERRUPTED)
            self.assertIn("interrupted", err2)

    def test_lost_report_exits_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                tmod,
                "dispatch",
                side_effect=ak_exit.ReportNotWrittenError("broken pipe"),
            ):
                code, _, err = _run_cli(["--album", tmp, "--mode", "scan"])
            self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)
            self.assertIn("broken pipe", err)

    def test_apply_track_error_and_interrupt_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            rules = _write_rules(root / "rules.toml")
            t1 = album / "01.mp3"
            t2 = album / "02.mp3"
            _write_mp3(t1, [TENC(encoding=3, text=["A"])])
            _write_mp3(t2, [TENC(encoding=3, text=["B"])])
            wiring = tmod.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _NOW,
                environ={"XDG_STATE_HOME": str(root / "state")},
            )

            with mock.patch.object(ta, "apply_track", side_effect=RuntimeError("boom")):
                code, out, _ = _run_cli(
                    ["--album", str(album), "--mode", "apply", "--rules", str(rules)],
                    wiring=wiring,
                )
            self.assertEqual(code, ak_exit.EXIT_TRACK_ERRORS)
            self.assertIn("error", out)

            # Simulate Ctrl-C during apply of first track.
            later = datetime(2026, 2, 1, 11, 0, 0, tzinfo=UTC)
            wiring2 = tmod.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: later,
                environ={"XDG_STATE_HOME": str(root / "state")},
            )
            with mock.patch.object(ta, "apply_track", side_effect=KeyboardInterrupt()):
                code2, _, err2 = _run_cli(
                    ["--album", str(album), "--mode", "apply", "--rules", str(rules)],
                    wiring=wiring2,
                )
            self.assertEqual(code2, ak_exit.EXIT_INTERRUPTED)
            self.assertIn("interrupted", err2)

    def test_record_error_stops_apply_with_exit_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            rules = _write_rules(root / "rules.toml")
            t1 = album / "01.mp3"
            t2 = album / "02.mp3"
            _write_mp3(t1, [TENC(encoding=3, text=["A"])])
            _write_mp3(t2, [TENC(encoding=3, text=["B"])])
            wiring = tmod.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _NOW,
                environ={"XDG_STATE_HOME": str(root / "state")},
            )
            real_write = tm.write_manifest
            calls = 0

            def fail_second(run_dir: Path, manifest: tr.Manifest) -> None:
                nonlocal calls
                calls += 1
                if calls >= 2:
                    raise OSError("disk full")
                real_write(run_dir, manifest)

            with mock.patch.object(tm, "write_manifest", side_effect=fail_second):
                code, out, err = _run_cli(
                    ["--album", str(album), "--mode", "apply", "--rules", str(rules)],
                    wiring=wiring,
                )
            self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)
            self.assertIn("disk full", err)
            self.assertIn("removed TENC", out)
            self.assertIn("02.mp3", out)
            self.assertIn("not reached", out)

    def test_scan_and_apply_json_and_accept_refusal_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            t1 = album / "01.mp3"
            _write_mp3(t1, [TENC(encoding=3, text=["A"])])
            # Plant an unknown entry inside .tagsmith/ so accept refuses.
            run_parent = album / tl.RUN_FOLDER_NAME
            run_parent.mkdir(parents=True)
            (run_parent / "stray.txt").write_text("x", encoding="utf-8", newline="\n")

            code, out, _ = _run_cli(["--album", str(album), "--mode", "accept"])
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            self.assertIn("refused", out)

            # Also cover scan_album directly with --track.
            rules = _write_rules(root / "rules.toml")
            report = trun.scan_album(
                album,
                tmod.load_rules_for_cli(rules, {}),
                track=t1,
            )
            self.assertEqual(len(report.plans), 1)
            self.assertTrue(report.has_changes)

    def test_report_edge_cases_for_scan_apply_undo_accept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            state = root / "state"
            rules = _write_rules(root / "rules.toml")
            t1 = album / "01.mp3"
            # Only a character fold (no removed frames), plus duplicate date & unruled TCOM.
            _write_mp3(
                t1,
                [
                    TIT2(encoding=3, text=["Cafe\u0301"]),
                    TDRC(encoding=3, text=["2026"]),
                    TYER(encoding=3, text=["2026"]),
                    TCOM(encoding=3, text=["Composer"]),
                ],
            )
            wiring = tmod.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: _NOW,
                environ={"XDG_STATE_HOME": str(state)},
            )
            code, sout, _ = _run_cli(
                ["--album", str(album), "--mode", "scan", "--rules", str(rules)],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("unruled TCOM", sout)

            # Direct check of duplicate-frame notice formatting in scan text.
            import ts_fields as tf
            import ts_inspect as ti

            dup_plan = ti.TrackPlan(
                path=t1,
                field_findings=(
                    tf.FieldFinding(
                        key="DUPLICATE:TYER",
                        action=tf.FieldAction.PROTECTED,
                        sample="2026",
                        duplicate=True,
                    ),
                ),
                text_checks=(),
            )
            dup_report = trun.ScanReport(
                album=album, rules_digest="0" * 64, plans=(dup_plan,)
            )
            self.assertIn(
                "notice DUPLICATE:TYER",
                trep.format_scan_text(dup_report, prog="album.py"),
            )

            code, aout, _ = _run_cli(
                ["--album", str(album), "--mode", "apply", "--rules", str(rules)],
                wiring=wiring,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("folded 1 text value(s)", aout)

            # Accept real text output (archived line).
            code, acc_out, _ = _run_cli(
                ["--album", str(album), "--mode", "accept"], wiring=wiring
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("archived:", acc_out)

            # Undo text report with not_reached track.
            undo_rep = tu.UndoReport(
                run_id="20260201T100000Z",
                newest=True,
                results=(),
                interrupted=True,
                not_reached=("02.mp3",),
            )
            self.assertIn(
                "not reached",
                trep.format_undo_text(undo_rep, album=album, prog="album.py"),
            )

            # Accept text report with removal error.
            import ts_accept as tac

            err_rep = tac.AcceptReport(
                found=True,
                dry_run=False,
                runs=("20260201T100000Z",),
                refusals=(),
                records_dir=state / "tagsmith" / "accepted" / "x",
                error="permission denied",
            )
            self.assertIn(
                "error: permission denied",
                trep.format_accept_text(err_rep, album=album, prog="album.py"),
            )
            # Orphaned leftover accept text reports (dry-run, real, and real with error).
            left_dry = tac.AcceptReport(found=True, dry_run=True, runs=(), refusals=())
            self.assertIn(
                "would remove leftover",
                trep.format_accept_text(left_dry, album=album, prog="album.py"),
            )
            left_done = tac.AcceptReport(
                found=True, dry_run=False, runs=(), refusals=()
            )
            self.assertIn(
                "removed leftover",
                trep.format_accept_text(left_done, album=album, prog="album.py"),
            )
            left_err = tac.AcceptReport(
                found=True, dry_run=False, runs=(), refusals=(), error="busy"
            )
            left_err_text = trep.format_accept_text(
                left_err, album=album, prog="album.py"
            )
            self.assertIn("error: busy", left_err_text)
            self.assertNotIn("removed leftover", left_err_text)


if __name__ == "__main__":
    unittest.main()
