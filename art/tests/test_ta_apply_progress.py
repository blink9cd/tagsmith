"""Tests for `art --mode apply --progress-lines`, and the undo state's place in a report.

The flag streams the run's record line and each track's count to stdout as the run
goes, and ends the counts line with the undo state, which is measured before the report
is written so a failure to measure it is never read as a lost report.
"""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import art  # noqa: E402 - import follows the sys.path bootstrap
import art_cli_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - beside this module
import ta_apply  # noqa: E402 - on sys.path through art's bootstrap
import ta_embed  # noqa: E402 - on sys.path through art's bootstrap
import ta_plan  # noqa: E402 - on sys.path through art's bootstrap
import ts_undo_state  # noqa: E402 - on sys.path through art's bootstrap
from apply_case import _RULES  # noqa: E402 - beside this module
from ta_plan import ApplyOptions  # noqa: E402 - on sys.path through art's bootstrap

#: The run id the fixed clock gives the first apply.
_FIRST: Final = "20261214T000000Z"
#: The program name the reports are headed with.
_PROG: Final = "art"
#: Exit code of a run that cannot go on.
_CANNOT_RUN: Final = 2
#: The record line of the first apply.
_BACKUP: Final = f"backup: .tagsmith-art/{_FIRST}/"
#: What a report that could not be written says.
_LOST_REPORT: Final = "could not write the report"
#: The stderr line of a run whose undo state could not be read.
_STATE_UNREADABLE: Final = f"{_PROG}: undo state unreadable: unlistable"


class ApplyProgressCase(art_cli_case.CliCase):
    """The CLI fixture album, run through `art.main` under a fixed program name."""

    def run_named(self, *argv: str) -> tuple[int, str, str]:
        """Run `art.main` named *_PROG* with *argv*: exit code, stdout, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art.main(
                ["--album", str(self.album), *argv], wiring=self.wiring(), prog=_PROG
            )
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def counts(out: str) -> str:
        """The report's counts line."""
        return next(
            line
            for line in out.splitlines()
            if line.startswith(("changed ", "would change "))
        )


class ApplyProgressLinesTest(ApplyProgressCase):
    """`--progress-lines` on apply: the record, each track, then the counts and state."""

    def test_the_three_line_kinds_come_in_order(self) -> None:
        code, out, err = self.run_named("--mode", "apply", "--progress-lines")
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(
            lines[:4],
            ["Checking the cover", "Preparing the cover", _BACKUP, "track 1 of 1"],
        )
        self.assertEqual(
            self.counts(out),
            "changed 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 1",
        )
        self.assertGreater(lines.index(self.counts(out)), 1)

    def test_without_the_flag_no_line_is_streamed_and_the_counts_are_todays(
        self,
    ) -> None:
        code, out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)
        self.assertNotIn("backup:", out)
        self.assertNotIn("track 1 of 1", out)
        self.assertEqual(self.counts(out), "changed 1 · unchanged 0 · errors 0")

    def test_the_backup_line_reaches_stdout_before_the_first_track_is_written(
        self,
    ) -> None:
        seen: list[str] = []
        out = io.StringIO()
        real = ta_embed.embed_track

        def watching(*args: Any, **kwargs: Any) -> Any:
            seen.append(out.getvalue())
            return real(*args, **kwargs)

        with (
            mock.patch.object(ta_embed, "embed_track", watching),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            art.main(
                ["--album", str(self.album), "--mode", "apply", "--progress-lines"],
                wiring=self.wiring(),
            )
        self.assertEqual(seen, ["\n".join((*ta_plan.STAGES, _BACKUP, ""))])

    def test_a_dry_run_prints_no_backup_line(self) -> None:
        code, out, err = self.run_named(
            "--mode", "apply", "--dry-run", "--progress-lines"
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn("backup:", out)
        self.assertNotIn("track 1 of 1", out)
        self.assertEqual(
            self.counts(out),
            "would change 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 0",
        )

    def test_a_second_apply_with_nothing_to_change_prints_no_backup_line(
        self,
    ) -> None:
        code, _out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_named("--mode", "apply", "--progress-lines")
        self.assertEqual(code, 0, err)
        self.assertNotIn("backup:", out)
        self.assertEqual(
            self.counts(out),
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 1",
        )

    def test_a_refused_square_prints_its_counts_with_the_undo_state(self) -> None:
        code, _out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)
        af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")],
            frames={"TPE2": "Band", "TALB": "Record"},
        )
        code, out, err = self.run_named(
            "--mode", "apply", "--square", "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("refused:", err)
        self.assertNotIn("backup:", out)
        self.assertEqual(
            self.counts(out),
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 1 · previews 1",
        )

    def test_an_unreadable_state_keeps_the_runs_exit_and_drops_the_suffix(
        self,
    ) -> None:
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            code, out, err = self.run_named("--mode", "apply", "--progress-lines")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.counts(out), "changed 1 · unchanged 0 · errors 0")
        self.assertEqual(err.splitlines()[-1], _STATE_UNREADABLE)
        self.assertNotIn(_LOST_REPORT, err)


class ApplyProgressOutTest(ApplyProgressCase):
    """`apply_album_art` sends the record line and each count to *progress_out*."""

    def test_progress_out_receives_the_record_then_each_count(self) -> None:
        sent: list[str] = []
        ta_apply.apply_album_art(
            self.album,
            _RULES,
            ApplyOptions(),
            ta_apply.ApplyWiring(
                self.wiring().acquire_lock,
                self.wiring().now,
                self.wiring().run,
                self.wiring().which,
            ),
            dry_run=False,
            progress_out=sent.append,
        )
        self.assertEqual(sent, [*ta_plan.STAGES, _BACKUP, "track 1 of 1"])


class UndoStateOrderTest(ApplyProgressCase):
    """Carried from the undo review: the state and the record line, in the right place."""

    def test_an_unreadable_undo_state_keeps_the_undos_exit(self) -> None:
        code, _out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            code, out, err = self.run_named("--mode", "undo", "--progress-lines")
        self.assertEqual(code, 0, err)
        self.assertIn("\nundone 1 · unchanged 0 · already undone 0 · errors 0\n", out)
        self.assertIn(_STATE_UNREADABLE, err.splitlines())
        self.assertNotIn(_LOST_REPORT, err)

    def test_an_unreadable_manifest_prints_no_backup_line(self) -> None:
        code, _out, err = self.run_named("--mode", "apply")
        self.assertEqual(code, 0, err)
        manifest = self.album / ".tagsmith-art" / _FIRST / "manifest.json"
        manifest.write_bytes(b"not json")
        code, out, _err = self.run_named(
            "--mode", "undo", "--pending", "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
