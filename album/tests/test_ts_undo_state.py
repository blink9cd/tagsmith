"""Tests for `ts_undo_state`: which half, if either, an undo can take next."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_ALBUM_DIR = _HERE.parent
sys.path[:0] = [str(_ALBUM_DIR / "src"), str(_HERE)]

import ts_layout  # noqa: E402 - import follows path bootstrap
import ts_undo_state  # noqa: E402 - import follows path bootstrap
from run_fixtures import art_run as _art_run  # noqa: E402 - beside this module
from run_fixtures import tag_run as _tag_run  # noqa: E402 - beside this module
from ts_records import RunState  # noqa: E402 - import follows path bootstrap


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


class _AlbumCase(unittest.TestCase):
    """Gives each test an empty album folder of its own."""

    def setUp(self) -> None:
        """Make the album folder, removed after the test."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.album = Path(tmp.name)


class UndoNextTests(_AlbumCase):
    """`undo_next` names the half whose pending run is newer."""

    def test_no_runs_is_none(self) -> None:
        self.assertEqual(ts_undo_state.undo_next(self.album), "none")

    def test_newest_pending_half_wins(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        _art_run(self.album, "20261215T100005Z", RunState.COMPLETE)
        self.assertEqual(ts_undo_state.undo_next(self.album), "art")

    def test_a_newer_tag_run_wins_over_an_older_art_run(self) -> None:
        _art_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        _tag_run(self.album, "20261215T100005Z", RunState.COMPLETE)
        self.assertEqual(ts_undo_state.undo_next(self.album), "tags")

    def test_suffixes_order_as_numbers_not_as_text(self) -> None:
        _tag_run(self.album, "20261215T100000Z-2", RunState.COMPLETE)
        _art_run(self.album, "20261215T100000Z-10", RunState.COMPLETE)
        self.assertEqual(ts_undo_state.undo_next(self.album), "art")

    def test_undone_art_run_hands_back_to_tags(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        _art_run(self.album, "20261215T100005Z", RunState.UNDONE)
        self.assertEqual(ts_undo_state.undo_next(self.album), "tags")

    def test_only_an_art_run_pending_is_art(self) -> None:
        _tag_run(self.album, "20261215T100005Z", RunState.UNDONE)
        _art_run(self.album, "20261215T100000Z", RunState.BACKED_UP)
        self.assertEqual(ts_undo_state.undo_next(self.album), "art")

    def test_every_run_undone_is_none(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.UNDONE)
        _art_run(self.album, "20261215T100005Z", RunState.UNDONE)
        self.assertEqual(ts_undo_state.undo_next(self.album), "none")

    def test_counts(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 1), ("undo art", 0)),
        )

    def test_counts_name_art_when_art_is_next(self) -> None:
        _art_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 0), ("undo art", 1)),
        )

    def test_counts_are_both_zero_with_nothing_to_undo(self) -> None:
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 0), ("undo art", 0)),
        )

    def test_pending_halves_lists_all_unaccepted_halves(self) -> None:
        self.assertEqual(ts_undo_state.pending_halves(self.album), ())
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        _art_run(self.album, "20261215T100005Z", RunState.UNDONE)
        self.assertEqual(ts_undo_state.pending_halves(self.album), ("tags",))
        _art_run(self.album, "20261215T100009Z", RunState.COMPLETE)
        self.assertEqual(ts_undo_state.pending_halves(self.album), ("tags", "art"))


class UndoStateSuffixTests(_AlbumCase):
    """`undo_state_suffix`: the counts, or none and one notice when they cannot be read."""

    def test_the_suffix_is_the_counts(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        said: list[str] = []
        suffix = ts_undo_state.undo_state_suffix(
            self.album, prog="tool", notice=said.append
        )
        self.assertEqual(suffix, (("undo tags", 1), ("undo art", 0)))
        self.assertEqual(said, [])

    def test_an_unreadable_state_is_no_suffix_and_one_notice(self) -> None:
        said: list[str] = []
        failing = mock.patch.object(
            ts_undo_state, "undo_state_counts", side_effect=OSError("unlistable")
        )
        with failing:
            suffix = ts_undo_state.undo_state_suffix(
                self.album, prog="tool", notice=said.append
            )
        self.assertEqual(suffix, ())
        self.assertEqual(said, ["tool: undo state unreadable: unlistable"])


class NewestPendingRunTests(_AlbumCase):
    """`newest_pending_run` passes over runs with nothing left to revert."""

    def test_newest_pending_skips_undone_runs(self) -> None:
        _art_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        _art_run(self.album, "20261215T100009Z", RunState.UNDONE)
        found = ts_undo_state.newest_pending_run(self.album, ts_layout.ART_PEER_LAYOUT)
        assert found is not None
        self.assertEqual(found.name, "20261215T100000Z")

    def test_no_pending_run_is_none(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.UNDONE)
        self.assertIsNone(
            ts_undo_state.newest_pending_run(self.album, ts_layout.TAGSMITH_LAYOUT)
        )

    def test_an_unreadable_run_is_pending(self) -> None:
        _tag_run(self.album, "20261215T100000Z", RunState.UNDONE)
        run = self.album / ts_layout.RUN_FOLDER_NAME / "20261215T100005Z"
        run.mkdir()
        (run / "manifest.json").write_text("{}", encoding="utf-8", newline="\n")
        self.assertEqual(
            ts_undo_state.newest_pending_run(self.album, ts_layout.TAGSMITH_LAYOUT),
            run,
        )

    def test_health_genres_run_participates_in_undo_state(self) -> None:
        import json

        run = self.album / ".tagsmith-health" / "genres" / "20261215T100010Z"
        run.mkdir(parents=True)
        (run / "manifest.json").write_text(
            json.dumps({"run_id": run.name, "state": "applied", "tracks": []}),
            encoding="utf-8",
            newline="\n",
        )
        _tag_run(self.album, "20261215T100000Z", RunState.COMPLETE)
        self.assertEqual(ts_undo_state.pending_halves(self.album), ("tags", "genres"))
        self.assertEqual(ts_undo_state.undo_next(self.album), "genres")
        self.assertEqual(
            ts_undo_state.undo_state_counts(self.album),
            (("undo tags", 0), ("undo art", 0)),
        )
        # Once undone, falls back to tags.
        (run / "manifest.json").write_text(
            json.dumps({"run_id": run.name, "state": "undone", "tracks": []}),
            encoding="utf-8",
            newline="\n",
        )
        # Non-run-id folder and plain file inside genres dir are ignored.
        (run.parent / "not-a-run").mkdir()
        (run.parent / "stray.txt").write_text("x", encoding="utf-8", newline="\n")
        self.assertEqual(ts_undo_state.pending_halves(self.album), ("tags",))
        self.assertEqual(ts_undo_state.undo_next(self.album), "tags")
        # Corrupt/unreadable genre manifest counts as pending (conservative).
        (run / "manifest.json").write_text("{bad", encoding="utf-8", newline="\n")
        self.assertEqual(ts_undo_state.undo_next(self.album), "genres")
        # Symlinked .tagsmith-health raises RunFolderLinkError.
        import ak_run_folders

        other_album = self.album / "linked_album"
        other_album.mkdir()
        _symlink_or_skip(
            self,
            other_album / ".tagsmith-health",
            self.album / ".tagsmith-health",
            target_is_directory=True,
        )
        with self.assertRaises(ak_run_folders.RunFolderLinkError):
            ts_undo_state.undo_next(other_album)
        notices: list[str] = []
        self.assertEqual(
            ts_undo_state.undo_state_suffix(
                other_album, prog="tagsmith", notice=notices.append
            ),
            (),
        )
        self.assertEqual(len(notices), 1)
        self.assertIn("undo state unreadable", notices[0])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
