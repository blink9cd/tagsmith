"""Tests for `tf_record`: the fix record's verdicts, its folder, and its file."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402, F401 - puts the tool's modules on sys.path
import tf_record  # noqa: E402 - on sys.path through fix_case
from ak_run_folders import RunFolderLinkError  # noqa: E402 - through fix_case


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


class MoreNotableTest(unittest.TestCase):
    """A track's outcome is the more notable of its two verdicts."""

    def test_an_error_over_a_change_over_unchanged_over_not_reached(self) -> None:
        cases = (
            ("error", "changed", "error"),
            ("changed", "unchanged", "changed"),
            ("unchanged", "not reached", "unchanged"),
            ("not reached", "not reached", "not reached"),
            ("unchanged", "error", "error"),
        )
        for tags, art, outcome in cases:
            with self.subTest(tags=tags, art=art):
                self.assertEqual(tf_record.more_notable(tags, art), outcome)

    def test_an_unknown_word_counts_as_not_reached(self) -> None:
        self.assertEqual(tf_record.more_notable("odd", "unchanged"), "unchanged")


class StartRecordTest(unittest.TestCase):
    """`start_record` makes the folder exclusively and writes the first record."""

    def setUp(self) -> None:
        """An empty album folder of the test's own."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.album = Path(tmp.name).resolve()

    def test_the_first_record_has_every_track_not_reached(self) -> None:
        run_dir = tf_record.start_record(self.album, "20261215T100000Z", ["01.mp3"])
        self.assertEqual(run_dir, self.album / ".tagsmith" / "fix" / "20261215T100000Z")
        doc = json.loads((run_dir / "record.json").read_text(encoding="utf-8"))
        self.assertEqual(
            doc,
            {
                "schema": 1,
                "tags_run": None,
                "art_run": None,
                "find": "not reached",
                "square": "not reached",
                "tracks": [
                    {
                        "path": "01.mp3",
                        "tags": "not reached",
                        "art": "not reached",
                        "outcome": "not reached",
                        "changes": [],
                    }
                ],
                "notes": [],
                "step_errors": [],
                "off_square_text": None,
                "media": None,
            },
        )

    def test_a_second_fix_in_the_same_second_takes_the_next_suffix(self) -> None:
        tf_record.start_record(self.album, "20261215T100000Z", [])
        again = tf_record.start_record(self.album, "20261215T100000Z", [])
        self.assertEqual(again.name, "20261215T100000Z-2")

    def test_a_linked_fix_folder_is_refused_before_anything_is_made(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (self.album / ".tagsmith").mkdir()
        _symlink_or_skip(self, self.album / ".tagsmith" / "fix", outside.name)
        with self.assertRaises(RunFolderLinkError):
            tf_record.start_record(self.album, "20261215T100000Z", [])
        self.assertEqual(list(Path(outside.name).iterdir()), [])

    def test_a_linked_run_folder_is_refused(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        _symlink_or_skip(self, self.album / ".tagsmith", outside.name)
        with self.assertRaises(RunFolderLinkError):
            tf_record.start_record(self.album, "20261215T100000Z", [])


class RecordErrorFieldsTest(unittest.TestCase):
    """`FixTrack.error` and `FixRecord.step_errors` serialize and read back cleanly."""

    def test_combine_track_errors_handles_single_both_and_none(self) -> None:
        self.assertIsNone(tf_record.combine_track_errors(None, None))
        self.assertEqual(tf_record.combine_track_errors("bad tag", None), "bad tag")
        self.assertEqual(tf_record.combine_track_errors(None, "bad art"), "bad art")
        self.assertEqual(
            tf_record.combine_track_errors("bad tag", "bad art"),
            "tags: bad tag; art: bad art",
        )

    def test_with_half_error_merges_tags_then_art(self) -> None:
        tags_err = tf_record.with_half_error(None, "tags", "tag broke")
        self.assertEqual(tags_err, "tag broke")
        self.assertEqual(
            tf_record.with_half_error(tags_err, "art", None),
            "tag broke",
        )
        self.assertEqual(
            tf_record.with_half_error(tags_err, "art", "art broke"),
            "tags: tag broke; art: art broke",
        )
        self.assertEqual(
            tf_record.with_half_error(None, "art", "art broke"), "art broke"
        )

    def test_error_is_omitted_when_none_and_included_when_set(self) -> None:
        record = tf_record.FixRecord(
            step_errors=("find: network down",),
            tracks=(
                tf_record.fix_track("01.mp3", "unchanged", "unchanged"),
                tf_record.fix_track("02.mp3", "error", "not reached", error="corrupt"),
            ),
        )
        doc = json.loads(tf_record.record_bytes(record).decode("utf-8"))
        self.assertEqual(doc["step_errors"], ["find: network down"])
        self.assertNotIn("error", doc["tracks"][0])
        self.assertEqual(doc["tracks"][1]["error"], "corrupt")
        self.assertEqual(tf_record.record_from_dict(doc), record)

    def test_older_schema_1_record_without_error_or_step_errors_reads_cleanly(
        self,
    ) -> None:
        older = {
            "schema": 1,
            "tags_run": "20261215T100000Z",
            "art_run": None,
            "find": "not_needed",
            "square": None,
            "notes": ["Created folder.jpg"],
            "off_square_text": None,
            "media": {"before": "before.jpg", "after": "after.jpg"},
            "tracks": [
                {
                    "path": "01.mp3",
                    "tags": "changed",
                    "art": "unchanged",
                    "outcome": "changed",
                    "changes": ["Removed Encoded by"],
                }
            ],
        }
        parsed = tf_record.record_from_dict(older)
        self.assertEqual(parsed.step_errors, ())
        self.assertEqual(len(parsed.tracks), 1)
        self.assertIsNone(parsed.tracks[0].error)
        self.assertEqual(parsed.media, tf_record.MediaPair("before.jpg", "after.jpg"))

    def test_record_from_dict_rejects_invalid_types_and_take_picture_suffix(
        self,
    ) -> None:
        import tf_media

        for bad_doc in (
            {"schema": True},
            {"schema": 2},
            {"schema": 1, "tags_run": 123},
            {"schema": 1, "notes": "not-a-list"},
            {"schema": 1, "media": "not-a-dict"},
            {"schema": 1, "tracks": "not-a-list"},
            {"schema": 1, "tracks": ["not-a-dict"]},
            {"schema": 1, "tracks": [{"path": 1}]},
        ):
            with self.assertRaises(ValueError):
                tf_record.record_from_dict(bad_doc)
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            art_dir = album / ".tagsmith-art" / "run1"
            art_dir.mkdir(parents=True)
            (art_dir / "cover.exe").write_bytes(b"data")
            run_dir = album / ".tagsmith" / "fix" / "run1"
            run_dir.mkdir(parents=True)
            with self.assertRaises(ValueError):
                tf_media.take_picture(art_dir, "cover.exe", run_dir, "before")

    def test_take_pair_unlinks_before_when_after_fails(self) -> None:
        import ta_media
        import tf_media

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            art_dir = album / ".tagsmith-art" / "run1"
            art_dir.mkdir(parents=True)
            (art_dir / "before.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            (art_dir / "after.exe").write_bytes(b"bad")
            run_dir = album / ".tagsmith" / "fix" / "run1"
            run_dir.mkdir(parents=True)
            pair = ta_media.MediaPair(before="before.jpg", after="after.exe")
            with self.assertRaises(ValueError):
                tf_media._take_pair(art_dir, pair, run_dir)
            self.assertEqual(list(run_dir.iterdir()), [])
            pair_no_before = ta_media.MediaPair(before=None, after="after.exe")
            with self.assertRaises(ValueError):
                tf_media._take_pair(art_dir, pair_no_before, run_dir)

    def test_lookup_run_preserves_existing_record_error(self) -> None:
        import tf_steps
        import ts_layout

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            fixing = mock.MagicMock(album=album, record_error="earlier error")
            with mock.patch.object(
                tf_steps.tf_record, "new_run", side_effect=OSError("cannot list")
            ):
                got = tf_steps._lookup_run(
                    fixing, ts_layout.TAGSMITH_LAYOUT, frozenset()
                )
            self.assertIsNone(got)
            self.assertIn("earlier error", fixing.record_error)
            self.assertIn("cannot list", fixing.record_error)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
