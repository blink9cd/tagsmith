"""A fixed album through the tag half's accept and prune, with the real fix making it."""

from __future__ import annotations

import contextlib
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - puts the tool's modules on sys.path
import ak_accept  # noqa: E402 - on sys.path through fix_case
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ak_run_folders  # noqa: E402 - on sys.path through fix_case
import run_lock  # noqa: E402 - on sys.path through fix_case
import ta_apply  # noqa: E402 - on sys.path through fix_case
import ta_undo  # noqa: E402 - on sys.path through fix_case
import tf_record  # noqa: E402 - on sys.path through fix_case
import tf_steps  # noqa: E402 - on sys.path through fix_case
import ts_accept  # noqa: E402 - on sys.path through fix_case
import ts_manifest  # noqa: E402 - on sys.path through fix_case
import ts_prune  # noqa: E402 - on sys.path through fix_case
import ts_undo  # noqa: E402 - on sys.path through fix_case
from ak_album import LockHeldError  # noqa: E402 - on sys.path through fix_case
from ak_layout import ToolLayout  # noqa: E402 - on sys.path through fix_case
from ta_layout import ART_LAYOUT  # noqa: E402 - on sys.path through fix_case
from ts_layout import FIX_LOCK_NAME, TAGSMITH_LAYOUT  # noqa: E402 - through fix_case

#: The refusal while the first fix of a case is running.
_RUNNING = f"fix/{fix_case.FIRST_ID}: a fix of this album is still running"


class FixedAlbumCase(fix_case.FixCase):
    """An album whose fix makes a tag run and an art run."""

    def setUp(self) -> None:
        """One track with a frame to drop and a cover, and no sidecar yet."""
        super().setUp()
        self.track(cover=af.jpeg_bytes(990, 990), tenc=True)

    def accept(self, layout: ToolLayout = TAGSMITH_LAYOUT) -> ts_accept.AcceptReport:
        """Accept on the album: the tag half's, unless *layout* is the art half's."""
        return ts_accept.accept_album(
            self.album,
            dry_run=False,
            acquire_lock=run_lock.acquire,
            environ=self.environ,
            now=self.clock(),
            layout=layout,
        )

    def prune(self) -> ts_prune.PruneReport:
        """The tag half's prune on the album."""
        return ts_prune.prune_album(
            self.album, dry_run=False, acquire_lock=run_lock.acquire
        )

    def undo_art(self) -> None:
        """Undo the art run, whose errors fail the test."""
        report = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(report.has_errors)

    def undo_tags(self) -> None:
        """Undo the tag run, whose errors fail the test."""
        run_dir = ak_run_folders.select_run(self.album, None, TAGSMITH_LAYOUT)
        manifest = ts_manifest.read_manifest(run_dir)
        report = ts_undo.undo_run(self.album, run_dir, manifest, newest=True)
        self.assertFalse(report.has_errors)


class AcceptAFixedAlbumTest(FixedAlbumCase):
    """Accept clears what a finished fix left, and never a running fix's runs."""

    def test_accept_clears_a_fixed_album_and_leaves_the_art_half(self) -> None:
        self.assertEqual(self.run_fix()[0], 0)
        report = self.accept()
        self.assertEqual(report.refusals, ())
        self.assertIsNone(report.error)
        self.assertEqual(report.discarded, ("fix",))
        if ak_accept.RENAMES_HELD_FOLDERS:
            self.assertFalse((self.album / ".tagsmith").exists())
        else:
            # On Windows the shared lock stays in `.tagsmith/` while `.tagsmith-art/`
            # still exists, and every run/fix entry is gone.
            self.assertEqual(
                [p.name for p in (self.album / ".tagsmith").iterdir()],
                [TAGSMITH_LAYOUT.lock_name],
            )
        (art_run,) = (self.album / ".tagsmith-art").iterdir()
        self.assertTrue((art_run / "after.jpg").is_file())
        self.undo_art()
        self.assertFalse((self.album / "folder.jpg").exists())

    def test_accept_between_the_steps_of_a_running_fix_is_refused(self) -> None:
        seen: list[ts_accept.AcceptReport] = []
        real = ta_apply.apply_album_art

        def art_after_an_accept(*args: object, **kwargs: object) -> object:
            seen.append(self.accept())
            return real(*args, **kwargs)  # type: ignore[arg-type]  # passed through

        with mock.patch.object(ta_apply, "apply_album_art", art_after_an_accept):
            self.assertEqual(self.run_fix()[0], 0)
        self.assertEqual(seen[0].refusals, (_RUNNING,))
        tags_run = self.record()["tags_run"]
        self.assertTrue((self.album / ".tagsmith" / tags_run).is_dir())
        self.assertEqual(self.accept().refusals, ())

    def test_a_fix_that_raises_frees_its_lock(self) -> None:
        with (
            mock.patch.object(tf_steps, "_tags_step", side_effect=KeyboardInterrupt),
            contextlib.suppress(KeyboardInterrupt),
        ):
            self.run_fix()
        self.assertEqual(self.accept().refusals, ())

    def test_a_record_line_that_cannot_be_written_frees_the_lock(self) -> None:
        with mock.patch.object(tf_steps, "_prepare", side_effect=OSError("lost")):
            self.assertEqual(self.run_fix()[0], 2)
        self.assertEqual(self.accept().refusals, ())

    def test_a_record_whose_lock_is_taken_is_not_started(self) -> None:
        def held(path: Path) -> run_lock.Lock | None:
            """The album's lock as it is, but never the record's."""
            return None if path.name == FIX_LOCK_NAME else run_lock.acquire(path)

        with self.assertRaises(LockHeldError):
            tf_record.start_running(self.album, fix_case.FIRST_ID, [], held)


class PruneAFixedAlbumTest(FixedAlbumCase):
    """Prune removes a fix record once neither half holds a run it names."""

    def test_the_record_stays_until_both_halves_runs_are_gone(self) -> None:
        self.run_fix()
        self.undo_art()
        self.undo_tags()
        report = self.prune()
        self.assertEqual([row.name for row in report.fixes], [fix_case.FIRST_ID])
        self.assertEqual(len(self.fix_runs()), 1)
        self.assertFalse(
            (self.album / ".tagsmith" / self.record()["tags_run"]).exists()
        )
        self.assertTrue(self.accept(ART_LAYOUT).ok)
        self.prune()
        self.assertEqual(self.fix_runs(), [])

    def test_prune_inside_a_running_fix_keeps_its_record(self) -> None:
        self.run_fix()
        (run_dir,) = self.fix_runs()
        self.assertTrue(self.accept(ART_LAYOUT).ok)
        self.undo_tags()
        lock = run_lock.acquire(run_dir / FIX_LOCK_NAME)
        assert lock is not None  # nothing else holds a lock in this test's album
        self.addCleanup(lock.release)
        (row,) = self.prune().fixes
        self.assertFalse(row.removes)
        self.assertEqual(os.listdir(run_dir.parent), [run_dir.name])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
