"""Tests for `art --mode undo --pending` and `--progress-lines`, through the CLI."""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [
    str(_HERE.parent),
    str(_HERE.parent / "src"),
    str(_HERE),
    str(_HERE.parents[1] / "album" / "tests"),
]

import art  # noqa: E402 - import follows the sys.path bootstrap
import art_cli_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - beside this module
import run_fixtures as rf  # noqa: E402 - the album half's run fixtures
import ta_undo  # noqa: E402 - on sys.path through art's bootstrap
import ts_undo_state  # noqa: E402 - on sys.path through art's bootstrap
from ts_records import RunState  # noqa: E402 - on sys.path through art's bootstrap

#: The run ids the fixed clock gives the first and second apply.
_FIRST: Final = "20261214T000000Z"
_SECOND: Final = f"{_FIRST}-2"
#: The program name the reports are headed with.
_PROG: Final = "art"
#: Exit code of a run that cannot go on, and of a refused option.
_CANNOT_RUN: Final = 2
#: Today's plain undo report of the fixture album's one apply, byte for byte.
_GOLDEN_UNDO: Final = (
    f"art undo {_FIRST}: 1 track under Record\n"
    "\n"
    " #  track   status  details\n"
    " 1  01.mp3  undone  -\n"
    "\n"
    "undone 1 · unchanged 0 · already undone 0 · errors 0\n"
    "sidecar: folder.png: removed\n"
)


class UndoPendingCase(art_cli_case.CliCase):
    """The CLI fixture album, run through `art.main` under a fixed program name."""

    def run_named(self, *argv: str) -> tuple[int, str, str]:
        """Run `art.main` named *_PROG* with *argv*: exit code, stdout, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art.main(
                ["--album", str(self.album), *argv], wiring=self.wiring(), prog=_PROG
            )
        return code, out.getvalue(), err.getvalue()

    def refused(self, *argv: str) -> str:
        """Parse *argv*, asserting it exits 2 in the parser; return its stderr."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            art.main(["--album", str(self.album), *argv], wiring=self.wiring())
        self.assertEqual(caught.exception.code, _CANNOT_RUN)
        return err.getvalue()

    def apply(self) -> None:
        """Apply the default rules, asserting a clean exit."""
        code, _out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)

    def apply_twice(self) -> None:
        """Two runs: the first changes track 1, the second a track added after it."""
        self.apply()
        af.write_mp3_with_pictures(
            self.album / "02.mp3",
            [(3, "image/png", af.png_bytes(32, 32, text="two"), "")],
            frames={"TPE2": "Band", "TALB": "Record"},
        )
        self.apply()


class PendingTest(UndoPendingCase):
    """`--pending` takes the newest art run that is not fully undone."""

    def test_a_second_pending_undo_takes_the_older_run(self) -> None:
        self.apply_twice()
        code, out, err = self.run_named("--mode", "undo", "--pending")
        self.assertEqual(code, 0, err)
        self.assertIn(f"undo {_SECOND}:", out)
        code, out, err = self.run_named("--mode", "undo", "--pending")
        self.assertEqual(code, 0, err)
        self.assertIn(f"undo {_FIRST}:", out)
        self.assertIn("undone 1 ·", out)

    def test_a_plain_undo_takes_the_newest_run_again(self) -> None:
        self.apply_twice()
        self.run_named("--mode", "undo", "--pending")
        _code, out, _err = self.run_named("--mode", "undo")
        self.assertIn(f"undo {_SECOND}:", out)

    def test_pending_with_run_id_exits_2_naming_the_conflict(self) -> None:
        err = self.refused("--mode", "undo", "--pending", "--run-id", _FIRST)
        self.assertIn("--pending cannot be given with --run-id", err)

    def test_pending_outside_undo_is_refused(self) -> None:
        err = self.refused("--mode", "scan", "--pending")
        self.assertIn("--pending is only valid with --mode undo", err)

    def test_pending_with_every_run_undone_exits_2(self) -> None:
        self.apply()
        self.run_named("--mode", "undo")
        code, out, err = self.run_named("--mode", "undo", "--pending")
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn(f"no run to undo under {self.album}", err)

    def test_pending_keeps_the_peer_refusal(self) -> None:
        self.apply()
        rf.tag_run(self.album, "20261214T010000Z", RunState.COMPLETE)
        code, out, err = self.run_named("--mode", "undo", "--pending")
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn("undo those first", err)

    def test_art_undo_refuses_when_a_newer_identify_run_is_pending(self) -> None:
        self.apply()
        rf.write_run(
            self.album, ".tagsmith-identify", "20261214T010000Z", RunState.COMPLETE
        )
        code, out, err = self.run_named("--mode", "undo")
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn(".tagsmith-identify", err)
        self.assertIn("20261214T010000Z", err)


class ProgressLinesTest(UndoPendingCase):
    """`--progress-lines` names the run first and adds the undo state to the counts."""

    def test_backup_line_first_and_undo_state_measured_after(self) -> None:
        self.apply_twice()
        code, out, err = self.run_named("--mode", "undo", "--progress-lines")
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"backup: .tagsmith-art/{_SECOND}/")
        counts = next(line for line in lines if line.startswith("undone "))
        self.assertEqual(
            counts,
            "undone 1 · unchanged 1 · already undone 0 · errors 0"
            " · undo tags 0 · undo art 1",
        )
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 0), ("undo art", 1)),
        )

    def test_backup_line_is_written_before_the_undo_starts(self) -> None:
        self.apply()
        seen: list[str] = []
        out = io.StringIO()
        real = ta_undo._undo_tracks

        def watching(*args: Any, **kwargs: Any) -> Any:
            seen.append(out.getvalue())
            return real(*args, **kwargs)

        with (
            mock.patch.object(ta_undo, "_undo_tracks", watching),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            art.main(
                ["--album", str(self.album), "--mode", "undo", "--progress-lines"],
                wiring=self.wiring(),
            )
        self.assertEqual(seen, [f"backup: .tagsmith-art/{_FIRST}/\n"])

    def test_progress_lines_with_json_exits_2(self) -> None:
        err = self.refused("--mode", "undo", "--progress-lines", "--json")
        self.assertIn("--progress-lines cannot be given with --json", err)

    def test_progress_lines_outside_apply_and_undo_is_refused(self) -> None:
        err = self.refused("--mode", "scan", "--progress-lines")
        self.assertIn("--progress-lines is only valid with --mode apply or undo", err)

    def test_without_either_flag_the_report_is_todays(self) -> None:
        self.apply()
        code, out, _err = self.run_named("--mode", "undo")
        self.assertEqual(code, 0)
        self.assertEqual(out, _GOLDEN_UNDO)
