"""Tests for the bounds on a fix's own work: the wait for the clock, and the run lookups.

The wait for the tag run's second ends at a deadline even on a clock that never moves,
and a run lookup that fails never replaces the fix's report or its interrupt.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ta_apply  # noqa: E402 - on sys.path through fix_case
import ta_rules  # noqa: E402 - on sys.path through fix_case
import ta_sources_config  # noqa: E402 - on sys.path through fix_case
import tf_record  # noqa: E402 - on sys.path through fix_case
import tf_steps  # noqa: E402 - on sys.path through fix_case
import ts_rules  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase  # noqa: E402 - beside this module

_ERRORS: Final = 1
_RECORD_LOST: Final = 3
_INTERRUPTED: Final = 130
_FINE: Final = af.jpeg_bytes(1000, 1000)


def _ticks(step: float) -> Iterator[float]:
    """Monotonic readings, *step* seconds apart, from 0."""
    reading = 0.0
    while True:
        yield reading
        reading += step


class WaitDeadlineTest(FixCase):
    """A clock that never passes the tag run's second ends the wait at its deadline."""

    def test_a_frozen_clock_fails_the_art_step_and_keeps_the_tags(self) -> None:
        self.clean_track(_FINE, tenc=True)
        wiring = self.wiring()
        frozen = mock.patch.object(
            fix_case.Clock, "__call__", lambda _s: fix_case.START
        )
        readings = _ticks(0.25)
        with frozen, mock.patch.object(tf_steps.time, "sleep") as slept:
            report = tf_steps.run_fix(
                self.album,
                ts_rules.load_rules(self.rules, self.environ),
                ta_rules.load_art_rules(self.rules, self.environ),
                ta_sources_config.load_sources(self.sources, self.environ),
                wiring,
                emit=lambda _line: None,
                monotonic=lambda: next(readings),
            )
        self.assertLess(slept.call_count, 10)
        (failed,) = report.step_errors
        self.assertEqual(failed.step, "art")
        self.assertIn("did not pass", failed.message)
        self.assertEqual(report.record.tags_run, fix_case.FIRST_ID)
        self.assertIsNone(report.record.art_run)
        self.assertFalse((self.album / ".tagsmith-art").exists())

    def test_through_the_command_a_stuck_clock_exits_1(self) -> None:
        self.clean_track(_FINE, tenc=True)
        frozen = mock.patch.object(
            fix_case.Clock, "__call__", lambda _s: fix_case.START
        )
        readings = _ticks(0.5)
        with (
            frozen,
            mock.patch.object(tf_steps.time, "sleep"),
            mock.patch.object(tf_steps.time, "monotonic", lambda: next(readings)),
        ):
            code, out, err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertIn("fix: art: ", err)
        self.assertIn("tags changed 1", self.counts(out))


class RunLookupTest(FixCase):
    """A run lookup that fails is kept as a message, never raised past the fix."""

    def failing_lookup(self) -> Any:
        """A patch making every lookup of the runs made during the fix fail."""
        return mock.patch.object(
            tf_record, "new_run", side_effect=OSError("unlistable")
        )

    def test_an_interrupted_art_step_still_exits_130(self) -> None:
        self.track(cover=af.png_bytes(1000, 1000, text="note"), mime="image/png")
        real = ta_apply.apply_album_art

        def stopped(*args: Any, **kwargs: Any) -> Any:
            real(*args, **kwargs)
            raise KeyboardInterrupt

        with mock.patch.object(ta_apply, "apply_album_art", stopped):
            with self.failing_lookup():
                code, _out, _err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED)

    def test_a_failed_art_step_keeps_the_lookups_message(self) -> None:
        self.track(cover=af.png_bytes(1000, 1000, text="note"), mime="image/png")
        failing = mock.patch.object(
            ta_apply, "apply_album_art", side_effect=OSError("late")
        )
        with failing, self.failing_lookup():
            code, out, _err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST)
        self.assertIn("error: art: late\n", out)
        self.assertIn("could not list the runs this fix made: unlistable", out)

    def test_a_successful_fix_keeps_its_report(self) -> None:
        self.clean_track(_FINE, tenc=True)
        with self.failing_lookup():
            code, out, err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST)
        self.assertIn("tags changed 1", self.counts(out))
        self.assertIn("could not list the runs this fix made: unlistable", err)
        self.assertEqual(self.record()["tags_run"], "20261215T100001Z")
