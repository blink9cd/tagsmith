"""Tests for `tagsmith fix` on whole albums: each step, its record, and its counts line.

Each case builds a temporary album, takes the real album lock, and runs `fix.main`
with a ticking clock and a `FakeFetch`, so no socket opens and no real library is read.
"""

from __future__ import annotations

import dataclasses
import io
import json
import sys
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import run_lock  # noqa: E402 - on sys.path through fix_case
import ta_apply  # noqa: E402 - on sys.path through fix_case
import ta_find  # noqa: E402 - on sys.path through fix_case
import ta_read  # noqa: E402 - on sys.path through fix_case
import tf_media  # noqa: E402 - on sys.path through fix_case
import tf_record  # noqa: E402 - on sys.path through fix_case
import tf_steps  # noqa: E402 - on sys.path through fix_case
import ts_run  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase, zero_counts  # noqa: E402 - beside this module
from ts_records import OutcomeStatus, TrackOutcome  # noqa: E402 - through fix_case

#: Exit codes the tests expect.
_OK: Final = 0
_CANNOT_RUN: Final = 2
_INTERRUPTED: Final = 130
#: Where a found cover's proposal and a big mismatch's previews are written.
_PROPOSAL: Final = Path(".tagsmith-art") / ".proposal"
_PREVIEWS: Final = Path(".tagsmith-art") / ".previews"
#: A cover the rules accept as it is: square, metadata-free, inside every limit.
_FINE: Final = af.jpeg_bytes(1000, 1000)


class CleanAlbumTest(FixCase):
    """An album with nothing to fix."""

    def test_no_runs_every_track_unchanged_and_counts_all_zero(self) -> None:
        self.clean_track(_FINE)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts())
        self.assertFalse((self.album / ".tagsmith-art").exists())
        record = self.record()
        self.assertEqual(record["schema"], 1)
        self.assertIsNone(record["tags_run"])
        self.assertIsNone(record["art_run"])
        self.assertEqual(record["find"], "not_needed")
        self.assertIsNone(record["square"])
        self.assertEqual(
            record["tracks"],
            [
                {
                    "path": "01.mp3",
                    "tags": "unchanged",
                    "art": "unchanged",
                    "outcome": "unchanged",
                    "changes": [],
                }
            ],
        )


class TagProblemsTest(FixCase):
    """Tag problems alone, then with cover metadata as well."""

    def test_tag_problems_only_leave_the_tags_to_undo(self) -> None:
        self.clean_track(_FINE, tenc=True)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(tags=1, undo_tags=1))
        record = self.record()
        self.assertIsNotNone(record["tags_run"])
        self.assertIsNone(record["art_run"])
        (track,) = record["tracks"]
        self.assertEqual(track["outcome"], "changed")

    def test_tag_problems_and_cover_metadata_leave_the_art_to_undo(self) -> None:
        self.track(
            cover=af.png_bytes(1000, 1000, text="note"), tenc=True, mime="image/png"
        )
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        # The track and the new sidecar: two art changes.
        self.assertEqual(self.counts(out), zero_counts(tags=1, art=2, undo_art=1))
        record = self.record()
        self.assertIsNotNone(record["tags_run"])
        self.assertIsNotNone(record["art_run"])
        self.assertGreater(str(record["art_run"]), str(record["tags_run"]))


class FindTest(FixCase):
    """A missing cover is searched for; what find says is counted."""

    def test_a_square_cover_found_is_proposed(self) -> None:
        self.track(cover=None)
        fetch = af.FakeFetch(
            {
                fix_case.DEEZER: fix_case.deezer_reply(),
                fix_case.COVER_URL: af.jpeg_bytes(1400, 1400),
            }
        )
        code, out, err = self.run_fix(fetch=fetch)
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(proposed=1, coverless=1))
        self.assertTrue((self.album / _PROPOSAL / "proposal.jpg").is_file())
        self.assertEqual(self.record()["find"], "proposed")

    def test_a_big_mismatch_found_proposes_both_crops(self) -> None:
        self.track(cover=None)
        fetch = af.FakeFetch(
            {
                fix_case.DEEZER: fix_case.deezer_reply(),
                fix_case.COVER_URL: af.jpeg_bytes(1600, 1000),
            }
        )
        code, out, err = self.run_fix(fetch=fetch)
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(proposed_big=1, coverless=1))
        for name in ("proposal-center.jpg", "proposal-split.jpg"):
            self.assertTrue((self.album / _PROPOSAL / name).is_file(), name)

    def test_nothing_found_is_counted_and_still_exits_0(self) -> None:
        self.track(cover=None)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(not_found=1, coverless=1))
        self.assertEqual(self.record()["find"], "nothing_found")

    def test_an_album_naming_no_artist_has_no_query(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames={})
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(not_found=1, coverless=1))
        self.assertEqual(self.record()["find"], "no_query")


class CoverShapeTest(FixCase):
    """A cover that is not square, or too big, is counted; nothing is changed."""

    def test_a_big_mismatch_writes_both_previews_and_changes_nothing(self) -> None:
        track = self.clean_track(af.jpeg_bytes(1250, 1000))
        before = fix_case.sha256(track)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(square_big=1))
        names = sorted(p.name for p in (self.album / _PREVIEWS).iterdir())
        self.assertEqual(names, ["proposal-center.jpg", "proposal-split.jpg"])
        self.assertEqual(fix_case.sha256(track), before)
        self.assertEqual(self.record()["square"], "big mismatch")

    def test_a_small_mismatch_is_counted_with_no_previews(self) -> None:
        self.clean_track(af.jpeg_bytes(1000, 990))
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(square=1))
        self.assertFalse((self.album / _PREVIEWS).exists())
        self.assertEqual(self.record()["square"], "small mismatch")

    def test_a_cover_over_the_limit_is_counted_for_shrinking(self) -> None:
        self.clean_track(af.jpeg_bytes(4000, 4000))
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(shrink=1))


class LockTest(FixCase):
    """The album's lock held by another run."""

    def test_a_held_lock_exits_2_with_the_message_and_no_record(self) -> None:
        self.clean_track(_FINE, tenc=True)
        held = run_lock.acquire(self.album / ".tagsmith" / "lock")
        assert held is not None
        self.addCleanup(held.release)
        code, out, err = self.run_fix()
        self.assertEqual(code, _CANNOT_RUN)
        self.assertEqual(out, "")
        self.assertIn("is held by another run of this album", err)
        self.assertEqual(self.fix_runs(), [])


class ProgressLinesTest(FixCase):
    """`--progress-lines`: the record, each half's tracks, find, then the counts."""

    def test_the_lines_come_in_order(self) -> None:
        self.track(
            cover=af.png_bytes(500, 500, text="note"), tenc=True, mime="image/png"
        )
        code, out, err = self.run_fix("--progress-lines", fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"record: .tagsmith/fix/{fix_case.FIRST_ID}/")
        order = [
            lines.index("tags: track 1 of 1"),
            lines.index("art: track 1 of 1"),
            lines.index("Finding a cover"),
        ]
        self.assertEqual(order, sorted(order))
        self.assertTrue(any(line.startswith("backup: .tagsmith/") for line in lines))
        self.assertTrue(
            any(line.startswith("backup: .tagsmith-art/") for line in lines)
        )
        self.assertEqual(lines[-1], self.counts(out))

    def test_without_the_flag_only_the_report_is_printed(self) -> None:
        self.clean_track(_FINE, tenc=True)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertFalse(any(line.startswith("record:") for line in out.splitlines()))
        self.assertNotIn("tags: track", out)
        self.assertNotIn("backup:", out)


class RecordAsItGoesTest(FixCase):
    """The record is rewritten after each step, and kept when a step is interrupted."""

    def test_the_record_holds_the_tag_step_before_the_art_step(self) -> None:
        self.clean_track(_FINE, tenc=True)
        seen: list[dict[str, Any]] = []

        def art_step(*_args: object, **_kwargs: object) -> object:
            seen.append(dict(self.record()))
            raise OSError("the art step failed")

        with mock.patch.object(ta_apply, "apply_album_art", art_step):
            code, out, _err = self.run_fix()
        self.assertEqual(code, 1)
        (first,) = seen
        self.assertIsNotNone(first["tags_run"])
        self.assertEqual(first["find"], "not reached")
        self.assertEqual(first["square"], "not reached")
        (track,) = first["tracks"]
        self.assertEqual((track["tags"], track["art"]), ("changed", "not reached"))
        self.assertIn("errors 1", self.counts(out))

    def test_an_interrupt_exits_130_and_keeps_the_record(self) -> None:
        self.clean_track(_FINE, tenc=True)
        stop = mock.patch.object(
            ta_apply, "apply_album_art", side_effect=KeyboardInterrupt
        )
        with stop, mock.patch("sys.stderr", io.StringIO()):
            code, _out, err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED, err)
        record = self.record()
        self.assertIsNotNone(record["tags_run"])

    def test_changed_list_write_error_exits_3_and_notices_stderr(self) -> None:
        self.clean_track(_FINE, tenc=True)
        bad_target = self.album.parent / "is_a_dir"
        bad_target.mkdir()
        code, _out, err = self.run_fix("--changed-list", str(bad_target))
        self.assertEqual(code, 3)
        self.assertIn("--changed-list", err)

    def test_changed_list_handles_tag_step_failure_with_no_art_report(self) -> None:
        self.clean_track(_FINE, tenc=True)
        changed_list = self.album.parent / "changed.txt"
        with mock.patch.object(ts_run, "apply_album", side_effect=OSError("tag boom")):
            code, _out, _err = self.run_fix("--changed-list", str(changed_list))
        self.assertEqual(code, 1)
        self.assertEqual(changed_list.read_text(encoding="utf-8"), "")


class ErrorRecordingTest(FixCase):
    """Track errors and whole-step errors are persisted in ``record.json``."""

    def test_tag_track_error_is_recorded_in_record_json_and_json_report(self) -> None:
        self.clean_track(_FINE, tenc=True)
        real = ts_run.apply_album

        def broken(*args: Any, **kwargs: Any) -> ts_run.ApplyReport:
            report = real(*args, **kwargs)
            bad = TrackOutcome(status=OutcomeStatus.ERROR, error="bad frame")
            return dataclasses.replace(report, outcomes=(("01.mp3", bad),))

        with mock.patch.object(ts_run, "apply_album", broken):
            code, out, _err = self.run_fix("--json")
        self.assertEqual(code, 1)
        record = self.record()
        self.assertEqual(record["tracks"][0]["error"], "bad frame")
        self.assertEqual(record["step_errors"], [])
        self.assertEqual(json.loads(out)["record"], record)

    def test_art_track_error_is_recorded_in_record_json(self) -> None:
        self.clean_track(_FINE)
        real = ta_apply.apply_album_art

        def broken(*args: Any, **kwargs: Any) -> ta_apply.ArtApplyReport:
            report = real(*args, **kwargs)
            bad = TrackOutcome(status=OutcomeStatus.ERROR, error="corrupt apic")
            return dataclasses.replace(report, outcomes=(("01.mp3", bad),))

        with mock.patch.object(ta_apply, "apply_album_art", broken):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, 1)
        self.assertEqual(self.record()["tracks"][0]["error"], "corrupt apic")

    def test_both_halves_failing_on_the_same_track_joins_both_errors(self) -> None:
        details = tf_media.RunDetails(
            self.album,
            self.album,
            tags=tf_media.HalfDetails(run_id="t1", errors={"01.mp3": "tag bad"}),
            art=tf_media.HalfDetails(run_id="a1", errors={"01.mp3": "art bad"}),
        )
        filled = details.with_known(tf_record.initial_record(["01.mp3"]))
        track = filled.tracks[0]
        self.assertEqual(track.error, "tags: tag bad; art: art bad")
        self.assertEqual(track.tags, "error")
        self.assertEqual(track.art, "error")
        self.assertEqual(track.outcome, "error")

    def test_manifest_error_backfills_only_not_reached_half_verdict(self) -> None:
        details = tf_media.RunDetails(
            self.album,
            self.album,
            tags=tf_media.HalfDetails(run_id="t1", errors={"01.mp3": "tag bad"}),
        )
        rec = tf_record.FixRecord(
            tracks=(tf_record.fix_track("01.mp3", tf_record.NOT_REACHED, "unchanged"),)
        )
        filled = details.with_known(rec)
        track = filled.tracks[0]
        self.assertEqual(track.tags, "error")
        self.assertEqual(track.art, "unchanged")
        self.assertEqual(track.outcome, "error")
        self.assertEqual(track.error, "tag bad")

    def test_step_errors_persist_for_tags_art_scan_find_and_square(self) -> None:
        self.clean_track(_FINE, tenc=True)
        with mock.patch.object(ts_run, "apply_album", side_effect=OSError("tag boom")):
            self.run_fix()
        self.assertEqual(self.record()["step_errors"], ["tags: tag boom"])

        self.setUp()
        self.clean_track(_FINE)
        with mock.patch.object(
            ta_apply, "apply_album_art", side_effect=OSError("art boom")
        ):
            self.run_fix()
        self.assertEqual(self.record()["step_errors"], ["art: art boom"])

        self.setUp()
        self.clean_track(_FINE)
        real_read = ta_read.read_album
        calls: list[int] = []

        def second_fails(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                raise OSError("scan boom")
            return real_read(*args, **kwargs)

        with mock.patch.object(ta_read, "read_album", second_fails):
            self.run_fix()
        self.assertEqual(self.record()["step_errors"], ["scan: scan boom"])

        self.setUp()
        self.track(cover=None)
        with mock.patch.object(ta_find, "find_album", side_effect=OSError("find boom")):
            self.run_fix()
        self.assertEqual(self.record()["step_errors"], ["find: find boom"])

        self.setUp()
        self.clean_track(af.jpeg_bytes(1250, 1000))
        with mock.patch.object(
            tf_steps, "write_square_previews", side_effect=OSError("square boom")
        ):
            self.run_fix()
        self.assertEqual(self.record()["step_errors"], ["square: square boom"])
