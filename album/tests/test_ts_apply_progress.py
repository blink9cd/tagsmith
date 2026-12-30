"""Tests for `album --mode apply --progress-lines`, and the undo state's place in a report.

Album apply already streams its record line and each track's count; the flag only adds
the undo state to the counts line. The state is measured before the report is written,
so a failure to measure it is never read as a lost report.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

from test_ts_undo_pending import UndoPendingCase  # noqa: E402 - beside this module
import ak_exit  # noqa: E402 - on sys.path once the album bootstrap ran
import ts_undo_state  # noqa: E402 - on sys.path once the album bootstrap ran

#: The first and second run ids the fixture's fixed clock gives.
_FIRST: Final = "20260201T100000Z"
_SECOND: Final = f"{_FIRST}-2"
#: The counts line of an apply that changes both tracks.
_COUNTS: Final = "changed 2 · unchanged 0 · errors 0"
#: What a report that could not be written says.
_LOST_REPORT: Final = "could not write the report"
#: The stderr line of a run whose undo state could not be read.
_STATE_UNREADABLE: Final = "album: undo state unreadable: unlistable"


class ApplyProgressLinesTest(UndoPendingCase):
    """`--progress-lines` on apply adds the undo state and changes nothing else."""

    def run_apply(self, *argv: str) -> str:
        """Apply the rules with *argv*, asserting a clean exit; return stdout."""
        code, out, err = self.run_album(
            "--mode", "apply", "--rules", str(self.rules), *argv
        )
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        return out

    def test_with_and_without_the_flag_differ_only_by_the_suffix(self) -> None:
        plain = self.run_apply()
        self.run_album("--mode", "undo")
        flagged = self.run_apply("--progress-lines").replace(_SECOND, _FIRST)
        expected = plain.replace(
            f"{_COUNTS}\n", f"{_COUNTS} · undo tags 1 · undo art 0\n"
        )
        self.assertNotEqual(expected, plain)
        self.assertEqual(flagged, expected)
        self.assertIn(f"backup: .tagsmith/{_FIRST}/\n", plain)

    def test_a_dry_run_carries_the_suffix_and_no_backup_line(self) -> None:
        out = self.run_apply("--dry-run", "--progress-lines")
        self.assertNotIn("backup:", out)
        self.assertTrue(
            out.endswith(
                "would change 2 · unchanged 0 · errors 0 · undo tags 0 · undo art 0\n"
            ),
            out,
        )

    def test_an_unreadable_state_keeps_the_runs_exit_and_drops_the_suffix(
        self,
    ) -> None:
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            code, out, err = self.run_album(
                "--mode", "apply", "--rules", str(self.rules), "--progress-lines"
            )
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        self.assertTrue(out.endswith(f"\n{_COUNTS}\n"), out)
        self.assertEqual(err.splitlines()[-1], _STATE_UNREADABLE)
        self.assertNotIn(_LOST_REPORT, err)


class UndoStateOrderTest(UndoPendingCase):
    """Carried from the undo review: the state and the record line, in the right place."""

    def test_an_unreadable_undo_state_keeps_the_undos_exit(self) -> None:
        self.apply()
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            code, out, err = self.run_album("--mode", "undo", "--progress-lines")
        self.assertEqual(code, ak_exit.EXIT_OK, err)
        self.assertTrue(
            out.endswith("\nundone 2 · unchanged 0 · already undone 0 · errors 0\n"),
            out,
        )
        self.assertIn(_STATE_UNREADABLE, err.splitlines())
        self.assertNotIn(_LOST_REPORT, err)

    def test_an_unreadable_manifest_prints_no_backup_line(self) -> None:
        self.apply()
        manifest = self.album / ".tagsmith" / _FIRST / "manifest.json"
        manifest.write_bytes(b"not json")
        code, out, _err = self.run_album(
            "--mode", "undo", "--pending", "--progress-lines"
        )
        self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
        self.assertEqual(out, "")


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
