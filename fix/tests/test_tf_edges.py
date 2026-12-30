"""Tests for the ways a fix stops short: a failed step, a lost record, an interrupt.

A step is made to fail by replacing the half's function it calls with a stand-in that
raises or returns a report saying so; everything else runs for real on a temporary album.
"""

from __future__ import annotations

import dataclasses
import io
import json
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix  # noqa: E402 - on sys.path through fix_case
import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ta_apply  # noqa: E402 - on sys.path through fix_case
import ta_find  # noqa: E402 - on sys.path through fix_case
import ta_read  # noqa: E402 - on sys.path through fix_case
import tf_media  # noqa: E402 - on sys.path through fix_case
import tf_record  # noqa: E402 - on sys.path through fix_case
import tf_steps  # noqa: E402 - on sys.path through fix_case
import ts_run  # noqa: E402 - on sys.path through fix_case
import ts_backup  # noqa: E402 - on sys.path through fix_case
import ts_undo_state  # noqa: E402 - on sys.path through fix_case
import run_lock  # noqa: E402 - on sys.path through fix_case
from ak_errors import ReadBackError  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase, zero_counts  # noqa: E402 - beside this module
from ts_records import OutcomeStatus, TrackOutcome  # noqa: E402 - through fix_case

_OK: Final = 0
_ERRORS: Final = 1
_CANNOT_RUN: Final = 2
_RECORD_LOST: Final = 3
_INTERRUPTED: Final = 130
_FINE: Final = af.jpeg_bytes(1000, 1000)
_ERROR: Final = TrackOutcome(status=OutcomeStatus.ERROR, error="it broke")


def _wrap_tags(change: Callable[[ts_run.ApplyReport], ts_run.ApplyReport]) -> Any:
    """A patch running the real tag apply and handing back *change* of its report."""
    real = ts_run.apply_album

    def run(*args: Any, **kwargs: Any) -> ts_run.ApplyReport:
        return change(real(*args, **kwargs))

    return mock.patch.object(ts_run, "apply_album", run)


def _wrap_art(
    change: Callable[[ta_apply.ArtApplyReport], ta_apply.ArtApplyReport],
) -> Any:
    """A patch running the real art apply and handing back *change* of its report."""
    real = ta_apply.apply_album_art

    def run(*args: Any, **kwargs: Any) -> ta_apply.ArtApplyReport:
        return change(real(*args, **kwargs))

    return mock.patch.object(ta_apply, "apply_album_art", run)


class TagStepTest(FixCase):
    """A tag apply that fails stops the fix before art is touched."""

    def test_a_raised_tag_step_is_an_error_and_art_is_not_reached(self) -> None:
        self.clean_track(_FINE, tenc=True)
        failing = mock.patch.object(ts_run, "apply_album", side_effect=OSError("no"))
        with failing:
            code, out, err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertIn("fix: tags: no\n", err)
        self.assertIn("error: tags: no\n", out)
        record = self.record()
        self.assertIsNone(record["tags_run"])
        self.assertEqual(record["find"], "not reached")
        self.assertFalse((self.album / ".tagsmith-art").exists())

    def test_a_track_error_in_the_tags_stops_the_art(self) -> None:
        self.clean_track(_FINE, tenc=True)

        def broken(report: ts_run.ApplyReport) -> ts_run.ApplyReport:
            return dataclasses.replace(report, outcomes=(("01.mp3", _ERROR),))

        with _wrap_tags(broken):
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertIn("errors 1", self.counts(out))
        (track,) = self.record()["tracks"]
        self.assertEqual((track["tags"], track["art"]), ("error", "not reached"))
        self.assertEqual(track["outcome"], "error")

    def test_an_interrupted_tag_run_exits_130(self) -> None:
        self.clean_track(_FINE, tenc=True)

        def stopped(report: ts_run.ApplyReport) -> ts_run.ApplyReport:
            return dataclasses.replace(report, interrupted=True)

        with _wrap_tags(stopped):
            code, _out, err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED)
        self.assertIn("interrupted", err)

    def test_a_tag_record_that_could_not_be_written_exits_3(self) -> None:
        self.clean_track(_FINE, tenc=True)

        def lost(report: ts_run.ApplyReport) -> ts_run.ApplyReport:
            return dataclasses.replace(report, record_error="the disk is full")

        with _wrap_tags(lost):
            code, out, _err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST)
        self.assertIn("errors 1", self.counts(out))

    def test_a_track_new_to_the_record_is_added_to_it(self) -> None:
        self.clean_track(_FINE, tenc=True)

        def grown(report: ts_run.ApplyReport) -> ts_run.ApplyReport:
            extra = ("02.mp3", TrackOutcome(status=OutcomeStatus.UNCHANGED))
            return dataclasses.replace(report, outcomes=(*report.outcomes, extra))

        with _wrap_tags(grown):
            code, _out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        paths = [t["path"] for t in self.record()["tracks"]]
        self.assertEqual(paths, ["01.mp3", "02.mp3"])


class ArtStepTest(FixCase):
    """An art apply that fails, stops, or errors at the run level."""

    def test_an_interrupted_art_run_stops_before_find(self) -> None:
        self.track(cover=af.png_bytes(500, 500, text="note"), mime="image/png")

        def stopped(report: ta_apply.ArtApplyReport) -> ta_apply.ArtApplyReport:
            return dataclasses.replace(
                report, outcomes=(), interrupted=True, not_reached=("01.mp3",)
            )

        with _wrap_art(stopped):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED)
        record = self.record()
        self.assertEqual(record["find"], "not reached")
        (track,) = record["tracks"]
        self.assertEqual(track["art"], "not reached")

    def test_run_level_art_errors_are_counted(self) -> None:
        self.track(cover=af.png_bytes(1000, 1000, text="note"), mime="image/png")

        def failed(report: ta_apply.ArtApplyReport) -> ta_apply.ArtApplyReport:
            return dataclasses.replace(
                report, sidecars=(), sidecar_error="no room", proposal_error="gone"
            )

        with _wrap_art(failed):
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.counts(out), zero_counts(art=1, errors=2, undo_art=1))


class LaterStepTest(FixCase):
    """The scan, find, and square steps each fail on their own."""

    def test_an_unreadable_album_after_the_art_step_skips_find_and_square(self) -> None:
        self.clean_track(_FINE)
        real = ta_read.read_album
        calls: list[int] = []

        def second_fails(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                raise OSError("unreadable")
            return real(*args, **kwargs)

        with mock.patch.object(ta_read, "read_album", second_fails):
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertIn("error: scan: unreadable\n", out)
        self.assertEqual(self.record()["find"], "not reached")

    def test_a_failed_find_is_recorded(self) -> None:
        self.track(cover=None)
        failing = mock.patch.object(ta_find, "find_album", side_effect=OSError("down"))
        with failing:
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.counts(out), zero_counts(errors=1, coverless=1))
        self.assertEqual(self.record()["find"], "error")

    def test_a_failed_square_step_is_recorded(self) -> None:
        self.clean_track(af.jpeg_bytes(1250, 1000))
        failing = mock.patch.object(
            tf_steps, "write_square_previews", side_effect=OSError("full")
        )
        with failing:
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.counts(out), zero_counts(errors=1))
        self.assertEqual(self.record()["square"], "error")

    def test_a_cover_no_longer_a_big_mismatch_writes_no_previews(self) -> None:
        self.clean_track(_FINE)
        rules = fix.ta_rules.load_art_rules(self.rules, self.environ)
        names = tf_steps.write_square_previews(self.album, rules, self.wiring())
        self.assertEqual(names, ())
        self.assertFalse((self.album / ".tagsmith-art").exists())


class RecordLostTest(FixCase):
    """A fix record that cannot be rewritten: the steps go on, and the fix exits 3."""

    def test_a_record_rewrite_that_fails_exits_3(self) -> None:
        self.clean_track(_FINE, tenc=True)
        real = tf_record.write_record
        calls: list[int] = []

        def later_fails(run_dir: Path, record: tf_record.FixRecord) -> None:
            calls.append(1)
            if len(calls) > 1:
                raise OSError("read-only")
            real(run_dir, record)

        with mock.patch.object(tf_record, "write_record", later_fails):
            code, out, err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST)
        self.assertIn("record error: could not write the fix record", out)
        self.assertIn("read-only", err)
        self.assertIn("undo tags 1", self.counts(out))

    def test_a_record_that_does_not_read_back_stops_no_step(self) -> None:
        self.track(
            cover=af.png_bytes(1000, 1000, text="n"), tenc=True, mime="image/png"
        )
        real = tf_record.write_record
        calls: list[int] = []

        def later_misread(run_dir: Path, record: tf_record.FixRecord) -> None:
            calls.append(1)
            real(run_dir, record)
            if len(calls) > 1:
                raise ReadBackError("record.json did not read back as written")

        with mock.patch.object(tf_record, "write_record", later_misread):
            code, out, err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST, err)
        self.assertIn("record error: could not write the fix record", out)
        self.assertIn("did not read back as written", err)
        # The art step ran after the tag step's record was lost.
        self.assertIn("tags changed 1 · art changed 2 ·", self.counts(out))

    def test_changed_list_error_overrides_track_error_exit(self) -> None:
        self.clean_track(_FINE, tenc=True)
        with (
            mock.patch.object(fix.ak_changed, "save_changed_list", return_value="fail"),
            mock.patch.object(fix.tf_report, "exit_code", return_value=1),
        ):
            code, _out, err = self.run_fix()
        self.assertEqual(code, _RECORD_LOST, err)
        self.assertIn("fail", err)


class KilledWhileReadingARunTest(FixCase):
    """What a half did is on disk before its run is read, which can take a while."""

    def test_each_run_and_its_verdicts_are_saved_before_the_run_is_read(self) -> None:
        self.track(
            cover=af.png_bytes(1000, 1000, text="n"), tenc=True, mime="image/png"
        )
        seen: list[dict[str, Any]] = []
        real = tf_media.read_half

        def look_then_read(*args: Any, **kwargs: Any) -> tf_media.HalfDetails:
            seen.append(self.record())
            return real(*args, **kwargs)

        with mock.patch.object(tf_media, "read_half", look_then_read):
            code, _out, err = self.run_fix()
        self.assertEqual((code, err), (_OK, ""))
        tags, art = seen
        last = self.record()
        self.assertEqual((tags["tags_run"], tags["art_run"]), (last["tags_run"], None))
        self.assertEqual(tags["tracks"][0]["tags"], "changed")
        self.assertEqual(art["art_run"], last["art_run"])
        self.assertIsNotNone(art["art_run"])
        self.assertEqual(art["tracks"][0]["art"], "changed")
        # What was already known of the tag half stays, and nothing is claimed yet of art.
        self.assertEqual(art["tracks"][0]["changes"], ["Removed Encoded by"])
        self.assertIsNone(art["media"])

    def test_a_failed_early_save_is_no_error_once_the_whole_one_lands(self) -> None:
        self.check_early_save_failure(OSError("busy"))

    def test_an_early_save_that_does_not_read_back_is_no_error_either(self) -> None:
        self.check_early_save_failure(ReadBackError("did not read back as written"))

    def check_early_save_failure(self, error: Exception) -> None:
        """Fail the tag run's early save alone with *error*: the fix is still clean."""
        self.clean_track(_FINE, tenc=True)
        real = tf_record.write_record
        failed: list[int] = []

        def early_fails(run_dir: Path, record: tf_record.FixRecord) -> None:
            if record.tags_run is not None and not failed:
                failed.append(1)
                raise error
            real(run_dir, record)

        with mock.patch.object(tf_record, "write_record", early_fails):
            code, _out, err = self.run_fix()
        self.assertEqual((failed, code, err), ([1], _OK, ""))
        self.assertEqual(self.record()["tracks"][0]["changes"], ["Removed Encoded by"])


class OptionsAndOutputTest(FixCase):
    """The command line: JSON, refused options, an album that cannot be fixed."""

    def test_json_carries_the_record_and_the_counts(self) -> None:
        self.clean_track(af.jpeg_bytes(1250, 1000), tenc=True)
        code, out, err = self.run_fix("--json")
        self.assertEqual(code, _OK, err)
        doc = json.loads(out)
        self.assertEqual(doc["mode"], "fix")
        self.assertEqual(doc["record_dir"], f".tagsmith/fix/{fix_case.FIRST_ID}/")
        self.assertEqual(doc["counts"]["tags changed"], 1)
        self.assertEqual(doc["counts"]["square big"], 1)
        self.assertEqual(doc["counts"]["undo tags"], 1)
        self.assertEqual(doc["previews"], ["proposal-center.jpg", "proposal-split.jpg"])
        self.assertEqual(doc["record"]["square"], "big mismatch")
        self.assertEqual(doc["step_errors"], [])

    def test_the_text_report_names_the_runs_the_proposal_and_the_previews(
        self,
    ) -> None:
        self.track(cover=None)
        fetch = af.FakeFetch(
            {
                fix_case.DEEZER: fix_case.deezer_reply(),
                fix_case.COVER_URL: af.jpeg_bytes(1400, 1400),
            }
        )
        code, out, err = self.run_fix(fetch=fetch)
        self.assertEqual(code, _OK, err)
        self.assertIn("find: proposed\n", out)
        self.assertIn("proposal written to .tagsmith-art/.proposal/\n", out)

    def test_progress_lines_with_json_is_refused(self) -> None:
        with (
            mock.patch("sys.stderr", io.StringIO()) as err,
            self.assertRaises(SystemExit) as stop,
        ):
            fix.main(["--album", str(self.album), "--json", "--progress-lines"])
        self.assertEqual(stop.exception.code, _CANNOT_RUN)
        self.assertIn("--progress-lines cannot be given with --json", err.getvalue())

    def test_an_album_with_no_tracks_cannot_run(self) -> None:
        code, out, err = self.run_fix()
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn("no tracks under", err)
        self.assertEqual(self.fix_runs(), [])

    def test_a_lost_progress_line_exits_3(self) -> None:
        self.clean_track(_FINE)
        lost = mock.patch.object(fix, "_write_stdout", side_effect=OSError("closed"))
        with lost:
            code, _out, err = self.run_fix("--progress-lines")
        self.assertEqual(code, _RECORD_LOST)
        self.assertIn("could not write the report", err)

    def test_an_unreadable_undo_state_drops_the_suffix_and_keeps_the_exit(
        self,
    ) -> None:
        self.clean_track(_FINE)
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertNotIn("undo tags", self.counts(out))
        self.assertIn("fix: undo state unreadable: unlistable", err)

    def test_the_real_wiring_is_used_when_none_is_given(self) -> None:
        with (
            mock.patch.object(fix, "real_wiring", return_value=self.wiring()),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            code = fix.main(["--album", str(self.album / "missing")])
        self.assertEqual(code, _CANNOT_RUN)


class ArtClockTest(FixCase):
    """The art run waits for the second to roll over, so its id orders after the tag run's."""

    def run_with_readings(self, same: int) -> tuple[int, str, str, list[datetime]]:
        """Run fix on a clock reading `START` *same* times, then ticking a second a call."""
        readings: list[datetime] = []

        def reading(case: fix_case.Clock) -> datetime:
            case.readings += 1
            extra = max(0, case.readings - same)
            readings.append(fix_case.START + timedelta(seconds=extra))
            return readings[-1]

        self.track(
            cover=af.png_bytes(1000, 1000, text="note"), tenc=True, mime="image/png"
        )
        with (
            mock.patch.object(fix_case.Clock, "__call__", reading),
            mock.patch.object(tf_steps.time, "sleep") as slept,
        ):
            code, out, err = self.run_fix()
        self.polls = slept.call_count
        return code, out, err, readings

    def test_the_art_run_waits_out_the_tag_runs_second(self) -> None:
        code, out, err, _readings = self.run_with_readings(same=5)
        self.assertEqual(code, _OK, err)
        record = self.record()
        self.assertEqual(record["tags_run"], fix_case.FIRST_ID)
        self.assertGreater(record["art_run"], record["tags_run"])
        self.assertEqual(self.polls, 3)
        self.assertIn("undo tags 0 · undo art 1", self.counts(out))

    def test_no_run_id_is_later_than_the_clock(self) -> None:
        code, _out, err, readings = self.run_with_readings(same=1)
        self.assertEqual(code, _OK, err)
        record = self.record()
        latest = ts_backup.run_id_base(max(readings))
        for run_id in (record["tags_run"], record["art_run"], self.fix_runs()[0].name):
            self.assertLessEqual(run_id, latest)
        self.assertEqual(self.polls, 0)


class ArtRunKeptTest(FixCase):
    """An art step stopped after making its run still names that run in the record."""

    def stopped_after_its_run(self, error: BaseException) -> Any:
        """A patch running the real art apply, then raising *error*."""
        real = ta_apply.apply_album_art

        def run(*args: Any, **kwargs: Any) -> Any:
            real(*args, **kwargs)
            raise error

        return mock.patch.object(ta_apply, "apply_album_art", run)

    def made_art_run(self) -> str:
        """The one art run under the album."""
        (run,) = [p.name for p in (self.album / ".tagsmith-art").iterdir()]
        return run

    def test_a_failed_art_step_records_the_run_it_made(self) -> None:
        self.track(cover=af.png_bytes(1000, 1000, text="note"), mime="image/png")
        with self.stopped_after_its_run(OSError("late")):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.record()["art_run"], self.made_art_run())

    def test_an_interrupted_art_step_leaves_the_final_record(self) -> None:
        self.track(cover=af.png_bytes(1000, 1000, text="note"), mime="image/png")
        with self.stopped_after_its_run(KeyboardInterrupt()):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED)
        self.assertEqual(self.record()["art_run"], self.made_art_run())


class LockBetweenStepsTest(FixCase):
    """A lock taken between the steps fails the art step with the lock's own words."""

    def test_the_step_error_is_the_tools_own_message(self) -> None:
        self.clean_track(_FINE, tenc=True)
        held: list[Any] = []

        def take_lock(report: ts_run.ApplyReport) -> ts_run.ApplyReport:
            held.append(run_lock.acquire(self.album / ".tagsmith" / "lock"))
            return report

        with _wrap_tags(take_lock):
            code, out, err = self.run_fix()
        held[0].release()
        lock = self.album / ".tagsmith" / "lock"
        said = f"art: {lock} is held by another run of this album"
        self.assertEqual(code, _ERRORS)
        self.assertIn(f"error: {said}\n", out)
        self.assertIn(f"fix: {said}\n", err)
