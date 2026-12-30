"""Tests for `ts_fix_records`: fix records as the tag half's accept and prune judge them."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ak_accept  # noqa: E402 - import follows src sys.path bootstrap
import ak_album  # noqa: E402 - import follows src sys.path bootstrap
import ak_run_folders  # noqa: E402 - import follows src sys.path bootstrap
import run_lock  # noqa: E402 - import follows src sys.path bootstrap
import ts_accept  # noqa: E402 - import follows src sys.path bootstrap
import ts_fix_records as tfr  # noqa: E402 - import follows src sys.path bootstrap
import ts_layout as tl  # noqa: E402 - import follows src sys.path bootstrap
import ts_prune  # noqa: E402 - import follows src sys.path bootstrap
import ts_report  # noqa: E402 - import follows src sys.path bootstrap

settings.register_profile(
    "tagsmith_ts_fix_records",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_fix_records")

_ID = "20261215T100000Z"
_TAGS = "20261215T100001Z"
_ART = "20261215T100003Z"
_NOW = datetime(2026, 12, 15, 11, 0, 0, tzinfo=UTC)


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


class FixRecordCase(unittest.TestCase):
    """An album holding only what each test puts in its run folders."""

    def setUp(self) -> None:
        """An empty album, a state folder beside it, and the fix folder's path."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.album = self.root / "album"
        self.album.mkdir()
        self.fixes = self.album / tl.RUN_FOLDER_NAME / tl.FIX_FOLDER_NAME

    def add_record(
        self,
        name: str = _ID,
        *,
        tags: object = _TAGS,
        art: object = _ART,
        text: str | None = None,
    ) -> Path:
        """A fix record naming the runs *tags* and *art*, or holding *text* as it is."""
        folder = self.fixes / name
        folder.mkdir(parents=True)
        body = json.dumps({"schema": 1, "tags_run": tags, "art_run": art})
        (folder / tl.FIX_RECORD_NAME).write_text(
            body if text is None else text, encoding="utf-8", newline="\n"
        )
        return folder

    def accept(self, *, dry_run: bool = False) -> ts_accept.AcceptReport:
        """The tag half's accept on the album."""
        return ts_accept.accept_album(
            self.album,
            dry_run=dry_run,
            acquire_lock=run_lock.acquire,
            environ={"XDG_STATE_HOME": str(self.root / "state")},
            now=_NOW,
        )

    def prune(self, *, dry_run: bool = False) -> ts_prune.PruneReport:
        """The tag half's prune on the album."""
        return ts_prune.prune_album(
            self.album, dry_run=dry_run, acquire_lock=run_lock.acquire
        )


class AcceptJudgesTheFixFolderTest(FixRecordCase):
    """Accept discards a fix folder of real run-id folders and refuses any other."""

    def test_records_are_discarded_whatever_each_holds(self) -> None:
        self.add_record()
        self.add_record("20261215T100500Z", text="{")
        (self.fixes / "20261215T100600Z").mkdir()
        report = self.accept()
        self.assertEqual((report.refusals, report.discarded), ((), ("fix",)))
        self.assertFalse((self.album / tl.RUN_FOLDER_NAME).exists())

    def test_an_unknown_entry_in_the_fix_folder_refuses_the_accept(self) -> None:
        folder = self.add_record()
        (self.fixes / "stray.txt").write_text("x", encoding="utf-8", newline="\n")
        (self.fixes / "not-a-run").mkdir()
        _symlink_or_skip(self, self.fixes / "20261215T100700Z", self.root)
        report = self.accept()
        self.assertEqual(
            report.refusals,
            (
                "fix/20261215T100700Z: unknown entry inside .tagsmith/fix",
                "fix/not-a-run: unknown directory inside .tagsmith/fix",
                "fix/stray.txt: unknown entry inside .tagsmith/fix",
            ),
        )
        self.assertEqual(report.discarded, ())
        self.assertTrue(folder.is_dir())

    def test_a_fix_folder_that_is_a_link_or_a_file_refuses_the_accept(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.fixes.parent.mkdir()
        _symlink_or_skip(self, self.fixes, outside)
        refused = ("fix: unknown entry inside .tagsmith",)
        self.assertEqual(self.accept().refusals, refused)
        self.fixes.unlink()
        self.fixes.write_text("x", encoding="utf-8", newline="\n")
        self.assertEqual(self.accept().refusals, refused)
        self.assertTrue(outside.is_dir())

    def test_a_link_inside_a_record_goes_and_its_target_stays(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("k", encoding="utf-8", newline="\n")
        folder = self.add_record()
        _symlink_or_skip(self, folder / "linked", outside)
        _symlink_or_skip(self, folder / tl.FIX_LOCK_NAME, outside / "keep.txt")
        self.assertEqual(self.accept().refusals, ())
        self.assertFalse(self.fixes.exists())
        self.assertTrue((outside / "keep.txt").is_file())

    def test_a_running_fix_refuses_the_accept_and_a_dead_one_does_not(self) -> None:
        folder = self.add_record()
        lock = run_lock.acquire(folder / tl.FIX_LOCK_NAME)
        assert lock is not None  # nothing else holds a lock in this test's album
        refused = (f"fix/{_ID}: a fix of this album is still running",)
        self.assertEqual(self.accept(dry_run=True).refusals, refused)
        self.assertEqual(self.accept().refusals, refused)
        lock.release()
        self.assertEqual(self.accept().refusals, ())

    def test_a_lock_that_cannot_be_tried_refuses_the_accept(self) -> None:
        folder = self.add_record()
        (folder / tl.FIX_LOCK_NAME).touch()

        def failing(path: Path) -> ak_album.HeldLock | None:
            """The album's lock as it is; the record's cannot be opened."""
            if path.name == tl.FIX_LOCK_NAME:
                raise PermissionError("no")
            return run_lock.acquire(path)

        report = ts_accept.accept_album(
            self.album,
            dry_run=False,
            acquire_lock=failing,
            environ={"XDG_STATE_HOME": str(self.root / "state")},
            now=_NOW,
        )
        self.assertEqual(
            report.refusals,
            (f"fix/{_ID}: cannot tell whether its fix is running (no)",),
        )

    def test_the_art_half_still_refuses_a_folder_named_fix(self) -> None:
        (self.album / tl.ART_RUN_FOLDER_NAME / tl.FIX_FOLDER_NAME).mkdir(parents=True)
        report = ts_accept.accept_album(
            self.album,
            dry_run=False,
            acquire_lock=run_lock.acquire,
            environ={"XDG_STATE_HOME": str(self.root / "state")},
            now=_NOW,
            layout=tl.ART_PEER_LAYOUT,
        )
        self.assertEqual(
            report.refusals, ("fix: unknown directory inside .tagsmith-art",)
        )

    @mock.patch.object(ak_accept, "_KEEP_SHARED_LOCK", False)  # POSIX keeps the lock
    @mock.patch.object(ak_accept, "RENAMES_HELD_FOLDERS", False)
    def test_the_records_go_where_a_held_folder_cannot_be_renamed(self) -> None:
        self.add_record()
        self.assertTrue(self.accept().ok)
        self.assertFalse((self.album / tl.RUN_FOLDER_NAME).exists())

    def test_tracks_in_an_album_folder_named_fix_are_still_found(self) -> None:
        track = self.album / "fix" / "01.mp3"
        track.parent.mkdir()
        track.touch()
        found = ak_album.discover_tracks(self.album, tl.TAGSMITH_LAYOUT)
        self.assertEqual(found.tracks, (track,))

    def test_an_accept_that_failed_does_not_say_the_records_went(self) -> None:
        folder = self.add_record()
        with (
            mock.patch.object(Path, "rename", side_effect=PermissionError("locked")),
            mock.patch.object(os, "rename", side_effect=PermissionError("locked")),
        ):
            report = self.accept()
        self.assertEqual((report.error, report.discarded), ("locked", ()))
        text = ts_report.format_accept_text(report, album=self.album, prog="album")
        self.assertNotIn("discarded", text)
        self.assertTrue(folder.is_dir())

    def test_the_report_says_the_records_go(self) -> None:
        self.add_record()
        dry = self.accept(dry_run=True)
        text = ts_report.format_accept_text(dry, album=self.album, prog="album")
        self.assertIn("would archive 0 manifest(s) and remove .tagsmith/", text)
        self.assertIn("would discard the fix records in .tagsmith/fix/", text)
        self.assertNotIn("leftover", text)
        done = self.accept()
        text = ts_report.format_accept_text(done, album=self.album, prog="album")
        self.assertIn("\ndiscarded the fix records in .tagsmith/fix/", text)
        doc = json.loads(ts_report.format_accept_json(done, album=self.album))
        self.assertEqual(doc["discarded"], ["fix"])


#: Any JSON a record could hold under a key, run ids and near misses among it.
_VALUES = st.one_of(
    st.none(), st.integers(), st.text(max_size=20), st.sampled_from([_TAGS, "../x"])
)


class NamedRunsFuzzTest(unittest.TestCase):
    """`named_runs` gives run ids or its own error, whatever the bytes."""

    @given(
        st.one_of(
            st.binary(max_size=200),
            st.fixed_dictionaries(
                {"schema": st.sampled_from([1, 2]), "tags_run": _VALUES},
                optional={"art_run": _VALUES},
            ).map(lambda doc: json.dumps(doc).encode()),
        )
    )
    def test_fuzz_named_runs(self, data: bytes) -> None:
        try:
            runs = tfr.named_runs(data)
        except tfr.FixRecordError:
            return
        for run_id, _layout in runs:
            self.assertIsNotNone(ak_run_folders.run_order(run_id))


class PruneFixRecordsTest(FixRecordCase):
    """Prune removes a record only when every run it names is gone from both halves."""

    def outcome(self, *, dry_run: bool = False) -> tfr.FixOutcome:
        """What prune says of the album's one record."""
        (row,) = self.prune(dry_run=dry_run).fixes
        return row.outcome

    def test_a_record_whose_runs_are_gone_is_removed(self) -> None:
        folder = self.add_record()
        self.assertEqual(self.outcome(dry_run=True), tfr.FixOutcome.REMOVE)
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.outcome(), tfr.FixOutcome.REMOVE)
        self.assertEqual(os.listdir(self.fixes), [])

    def test_a_run_left_in_either_half_keeps_the_record(self) -> None:
        folder = self.add_record()
        for half, run in ((tl.RUN_FOLDER_NAME, _TAGS), (tl.ART_RUN_FOLDER_NAME, _ART)):
            kept = self.album / half / run
            kept.mkdir(parents=True)
            (kept / "manifest.json").write_text("{", encoding="utf-8", newline="\n")
            with self.subTest(half=half):
                self.assertEqual(self.outcome(), tfr.FixOutcome.KEEP_RUN)
            (kept / "manifest.json").unlink()
            kept.rmdir()
        self.assertTrue(folder.is_dir())

    def test_a_dry_run_counts_the_runs_it_would_remove_as_gone(self) -> None:
        self.add_record(art=None)
        run = self.album / tl.RUN_FOLDER_NAME / _TAGS
        run.mkdir()  # no manifest: an unfinished backup, which prune removes
        report = self.prune(dry_run=True)
        self.assertEqual((report.removed, report.kept, report.errors), (2, 0, 0))
        self.assertTrue(run.is_dir())
        self.assertEqual(self.prune().removed, 2)
        self.assertEqual(os.listdir(self.fixes), [])

    def test_a_record_naming_no_run_is_kept(self) -> None:
        self.add_record(tags=None, art=None)
        self.assertEqual(self.outcome(), tfr.FixOutcome.KEEP_NO_RUN)

    def test_a_record_that_cannot_be_read_is_kept(self) -> None:
        texts = ("{", "[]", "{}", '{"schema": 2, "tags_run": null, "art_run": null}')
        bad_ids = ('{"schema": 1, "tags_run": 7, "art_run": null}',) + (
            '{"schema": 1, "tags_run": "../x", "art_run": null}',
        )
        deep = "[" * 100_000
        for number, text in enumerate((*texts, *bad_ids, deep), start=10):
            self.add_record(f"20261215T1000{number}Z", text=text)
        (self.fixes / "20261215T100900Z").mkdir()
        with mock.patch.object(tfr, "MAX_RECORD_BYTES", 200_000):
            report = self.prune()
        self.assertEqual(
            {row.outcome for row in report.fixes}, {tfr.FixOutcome.KEEP_UNREADABLE}
        )
        self.assertEqual((report.removed, report.kept), (0, 8))
        self.assertTrue(all(row.detail for row in report.fixes))

    def test_a_record_past_the_size_limit_is_kept(self) -> None:
        self.add_record()
        with mock.patch.object(tfr, "MAX_RECORD_BYTES", 8):
            self.assertEqual(self.outcome(), tfr.FixOutcome.KEEP_UNREADABLE)

    def test_a_running_fix_keeps_its_record(self) -> None:
        folder = self.add_record()
        lock = run_lock.acquire(folder / tl.FIX_LOCK_NAME)
        assert lock is not None  # nothing else holds a lock in this test's album
        self.addCleanup(lock.release)
        self.assertEqual(self.outcome(), tfr.FixOutcome.KEEP_RUNNING)

    def test_a_linked_art_folder_keeps_the_record(self) -> None:
        self.add_record()
        _symlink_or_skip(self, self.album / tl.ART_RUN_FOLDER_NAME, self.root)
        self.assertEqual(self.outcome(), tfr.FixOutcome.KEEP_UNREADABLE)

    def test_entries_that_are_no_record_are_left_out(self) -> None:
        self.add_record()
        (self.fixes / "stray.txt").touch()
        _symlink_or_skip(self, self.fixes / "20261215T100700Z", self.root)
        self.assertEqual([row.name for row in self.prune().fixes], [_ID])
        self.assertEqual(len(os.listdir(self.fixes)), 2)

    def test_a_linked_fix_folder_is_not_entered(self) -> None:
        outside = self.root / "outside"
        (outside / _ID).mkdir(parents=True)
        self.fixes.parent.mkdir()
        _symlink_or_skip(self, self.fixes, outside)
        self.assertEqual(self.prune().fixes, ())
        self.assertTrue((outside / _ID).is_dir())

    def test_a_failed_removal_is_an_error_and_the_next_prune_finishes_it(self) -> None:
        self.add_record()

        def fail(_path: Path) -> None:
            """A delete that cannot."""
            raise OSError("busy")

        report = ts_prune.prune_album(
            self.album, dry_run=False, acquire_lock=run_lock.acquire, delete=fail
        )
        self.assertEqual((report.removed, report.errors), (0, 1))
        self.assertEqual(report.fixes[0].error, "busy")
        self.assertEqual(os.listdir(self.fixes), [f"{_ID}.pruning"])
        self.assertEqual(self.outcome(), tfr.FixOutcome.REMOVE_LEFTOVER)
        self.assertEqual(os.listdir(self.fixes), [])

    def test_a_run_that_could_not_be_removed_keeps_its_record(self) -> None:
        folder = self.add_record(art=None)
        run = self.album / tl.RUN_FOLDER_NAME / _TAGS
        run.mkdir()  # no manifest: an unfinished backup, which prune removes
        real = Path.rename

        def locked(path: Path, target: Path) -> Path:
            """A rename that fails for the run alone, as a locked folder's does."""
            if path == run:
                raise PermissionError("locked")
            return real(path, target)

        with mock.patch.object(Path, "rename", locked):
            report = self.prune()
        self.assertEqual((report.removed, report.errors), (0, 1))
        self.assertEqual(report.fixes[0].outcome, tfr.FixOutcome.KEEP_RUN)
        self.assertTrue(run.is_dir())
        self.assertTrue(folder.is_dir())

    def test_a_fix_folder_that_cannot_be_listed_stops_prune_first(self) -> None:
        self.add_record()
        run = self.album / tl.RUN_FOLDER_NAME / _TAGS
        run.mkdir()  # no manifest: an unfinished backup, which prune removes
        real = Path.iterdir

        def shut(path: Path) -> Iterator[Path]:
            """A listing that fails for the fix folder alone."""
            if path == self.fixes:
                raise PermissionError("shut")
            return real(path)

        with (
            mock.patch.object(Path, "iterdir", shut),
            self.assertRaises(PermissionError),
        ):
            self.prune()
        self.assertTrue(run.is_dir())

    def test_a_leftover_goes_before_the_record_it_is_named_for(self) -> None:
        self.add_record()
        leftover = self.fixes / f"{_ID}.pruning"
        leftover.mkdir()
        (leftover / "after.jpg").touch()
        report = self.prune()
        self.assertEqual((report.removed, report.errors), (2, 0))
        self.assertEqual(os.listdir(self.fixes), [])

    def test_the_art_half_prune_leaves_the_records(self) -> None:
        folder = self.add_record()
        (self.album / tl.ART_RUN_FOLDER_NAME).mkdir()
        report = ts_prune.prune_album(
            self.album,
            dry_run=False,
            acquire_lock=run_lock.acquire,
            layout=tl.ART_PEER_LAYOUT,
        )
        self.assertEqual(report.fixes, ())
        self.assertTrue(folder.is_dir())

    def test_an_album_with_no_run_folder_is_left_without_one(self) -> None:
        self.assertEqual(self.prune().removed, 0)
        self.assertEqual(os.listdir(self.album), [])

    def test_the_album_lock_is_held_for_the_whole_prune(self) -> None:
        self.add_record()
        lock = run_lock.acquire(self.album / tl.RUN_FOLDER_NAME / tl.LOCK_NAME)
        assert lock is not None  # nothing else holds a lock in this test's album
        self.addCleanup(lock.release)
        with self.assertRaises(ak_album.LockHeldError):
            self.prune()

    def test_the_reports_list_each_record(self) -> None:
        self.add_record()
        report = self.prune(dry_run=True)
        text = ts_report.format_prune_text(report, album=self.album, prog="album")
        self.assertIn("0 runs, 1 fix record", text)
        self.assertIn(f"fix/{_ID}", text)
        self.assertIn("would remove 1", text)
        doc = json.loads(ts_report.format_prune_json(report, album=self.album))
        self.assertEqual(doc["removed"], 1)
        self.assertEqual(
            doc["rows"],
            [
                {
                    "name": f"fix/{_ID}",
                    "outcome": "removed: the runs it names are gone",
                    "error": None,
                    "detail": None,
                }
            ],
        )

    def test_named_runs_rejects_bool_and_float_schema(self) -> None:
        import ts_fix_records

        for bad in (b'{"schema": true}', b'{"schema": 1.0}'):
            with (
                self.subTest(bad=bad),
                self.assertRaises(ts_fix_records.FixRecordError),
            ):
                ts_fix_records.named_runs(bad)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
