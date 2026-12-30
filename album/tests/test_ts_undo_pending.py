"""Tests for `album --mode undo --pending` and `--progress-lines`, through the CLI."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from unittest import mock

from mutagen.id3 import ID3, TENC, TIT2

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import album as album_cli  # noqa: E402 - import follows path bootstrap
import ak_exit  # noqa: E402 - import follows path bootstrap
import run_fixtures as rf  # noqa: E402 - beside this module
import run_lock  # noqa: E402 - import follows path bootstrap
import ts_modes as tmod  # noqa: E402 - import follows path bootstrap
import ts_undo  # noqa: E402 - import follows path bootstrap
import ts_undo_state  # noqa: E402 - import follows path bootstrap
from ts_records import RunState  # noqa: E402 - import follows path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: The fixed clock: both applies of one test share it, so the second id takes ``-2``.
_NOW: Final = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
#: The first and second run ids the fixed clock gives.
_FIRST: Final = "20260201T100000Z"
_SECOND: Final = f"{_FIRST}-2"
#: The program name the reports are headed with.
_PROG: Final = "album"
#: Today's plain undo report of one apply over both tracks, byte for byte.
_GOLDEN_UNDO: Final = (
    f"album undo {_FIRST}: 2 tracks under Record\n"
    "\n"
    " #  track   status  details\n"
    " 1  01.mp3  undone  -\n"
    " 2  02.mp3  undone  -\n"
    "\n"
    "undone 2 · unchanged 0 · already undone 0 · errors 0\n"
)


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class UndoPendingCase(unittest.TestCase):
    """An album of two tracks each holding a `TENC` the rules remove."""

    def setUp(self) -> None:
        """Write the album, the rules, and the wiring under a temporary folder."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.album = root / "Record"
        for name in ("01.mp3", "02.mp3"):
            self._write_track(self.album / name)
        self.rules = root / "rules.toml"
        self.rules.write_text(
            'schema = 1\n[fields]\nremove = ["TENC"]\n', encoding="utf-8", newline="\n"
        )
        self.wiring = tmod.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ={"XDG_STATE_HOME": str(root / "state")},
        )

    @staticmethod
    def _write_track(path: Path) -> None:
        """Write a silent MP3 at *path* with a title and an encoder frame."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_AUDIO_FRAME)
        id3 = ID3()
        id3.add(TIT2(encoding=3, text=["Song"]))
        id3.add(TENC(encoding=3, text=["Enc"]))
        id3.save(path, v2_version=3)

    def run_album(self, *argv: str) -> tuple[int, str, str]:
        """Run `album.main` on the album with *argv*: exit code, stdout, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = album_cli.main(
                ["--album", str(self.album), *argv], wiring=self.wiring, prog=_PROG
            )
        return code, out.getvalue(), err.getvalue()

    def apply(self, *argv: str) -> None:
        """Apply the rules to the album, asserting a clean exit."""
        code, _out, err = self.run_album(
            "--mode", "apply", "--rules", str(self.rules), *argv
        )
        self.assertEqual(code, ak_exit.EXIT_OK, err)

    def apply_twice(self) -> None:
        """Two runs: the first changes track 1, the second track 2."""
        self.apply("--track", str(self.album / "01.mp3"))
        self.apply("--track", str(self.album / "02.mp3"))


class PendingTest(UndoPendingCase):
    """`--pending` takes the newest run that is not fully undone."""

    def test_a_second_pending_undo_takes_the_older_run(self) -> None:
        self.apply_twice()
        code, out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        self.assertIn(f"undo {_SECOND}:", out)
        code, out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        self.assertIn(f"undo {_FIRST}:", out)
        self.assertIn("undone 1 ·", out)

    def test_a_plain_undo_takes_the_newest_run_again(self) -> None:
        self.apply_twice()
        self.run_album("--mode", "undo", "--pending")
        _code, out, _err = self.run_album("--mode", "undo")
        self.assertIn(f"undo {_SECOND}:", out)

    def test_pending_with_run_id_exits_2_naming_the_conflict(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            album_cli.main(
                ["--album", str(self.album), "--mode", "undo", "--pending"]
                + ["--run-id", _FIRST]
            )
        self.assertEqual(caught.exception.code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("--pending cannot be given with --run-id", err.getvalue())

    def test_pending_outside_undo_is_refused(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            album_cli.main(["--album", str(self.album), "--mode", "scan", "--pending"])
        self.assertIn("--pending is only valid with --mode undo", err.getvalue())

    def test_pending_with_every_run_undone_exits_2(self) -> None:
        self.apply()
        self.run_album("--mode", "undo")
        code, out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn(f"no run to undo under {self.album}", err)

    def test_pending_with_no_run_exits_2(self) -> None:
        code, _out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("no run to undo under", err)

    def test_pending_refuses_a_linked_run_folder(self) -> None:
        elsewhere = self.album.parent / "elsewhere"
        rf.tag_run(elsewhere, _FIRST, RunState.COMPLETE)
        _symlink_or_skip(self, self.album / ".tagsmith", elsewhere / ".tagsmith")
        code, _out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertNotIn("no run to undo", err)

    def test_pending_keeps_the_peer_refusal(self) -> None:
        self.apply()
        rf.art_run(self.album, "20260201T110000Z", RunState.COMPLETE)
        code, out, err = self.run_album("--mode", "undo", "--pending")
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn("undo those first", err)


class ProgressLinesTest(UndoPendingCase):
    """`--progress-lines` names the run first and adds the undo state to the counts."""

    def test_backup_line_first_and_undo_state_measured_after(self) -> None:
        self.apply_twice()
        code, out, err = self.run_album("--mode", "undo", "--progress-lines")
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"backup: .tagsmith/{_SECOND}/")
        self.assertEqual(
            lines[-1],
            "undone 1 · unchanged 0 · already undone 0 · errors 0"
            " · undo tags 1 · undo art 0",
        )
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 1), ("undo art", 0)),
        )

    def test_backup_line_is_written_before_the_undo_starts(self) -> None:
        self.apply()
        seen: list[str] = []
        out = io.StringIO()
        real = ts_undo.undo_run

        def watching(*args: Any, **kwargs: Any) -> ts_undo.UndoReport:
            seen.append(out.getvalue())
            return real(*args, **kwargs)

        with (
            mock.patch.object(ts_undo, "undo_run", watching),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            album_cli.main(
                ["--album", str(self.album), "--mode", "undo", "--progress-lines"],
                wiring=self.wiring,
            )
        self.assertEqual(seen, [f"backup: .tagsmith/{_FIRST}/\n"])

    def test_with_pending_and_nothing_left_the_state_reads_zero(self) -> None:
        self.apply()
        code, out, _err = self.run_album(
            "--mode", "undo", "--pending", "--progress-lines"
        )
        self.assertEqual(code, ak_exit.EXIT_OK)
        self.assertTrue(out.endswith("· undo tags 0 · undo art 0\n"))

    def test_progress_lines_with_json_exits_2(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            album_cli.main(
                ["--album", str(self.album), "--mode", "undo"]
                + ["--progress-lines", "--json"]
            )
        self.assertEqual(caught.exception.code, ak_exit.EXIT_CANNOT_RUN)
        self.assertIn("--progress-lines cannot be given with --json", err.getvalue())

    def test_progress_lines_outside_apply_and_undo_is_refused(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            album_cli.main(
                ["--album", str(self.album), "--mode", "scan", "--progress-lines"]
            )
        self.assertIn(
            "--progress-lines is only valid with --mode apply or undo", err.getvalue()
        )

    def test_without_either_flag_the_report_is_todays(self) -> None:
        self.apply()
        code, out, _err = self.run_album("--mode", "undo")
        self.assertEqual(code, ak_exit.EXIT_OK)
        self.assertEqual(out, _GOLDEN_UNDO)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
