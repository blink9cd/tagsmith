"""Unit tests for `ts_backup.back_up_tracks`, the layout-parameterized backup seam."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import mp3_fixtures as mf  # noqa: E402 - beside this module
import ts_backup as tb  # noqa: E402 - follows sys.path bootstrap
from ak_layout import ToolLayout  # noqa: E402 - follows sys.path bootstrap


class BackUpTracksTest(unittest.TestCase):
    """`back_up_tracks` backs up only *dirty* tracks under the given layout."""

    def test_backs_up_dirty_tracks_under_another_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            one = mf.write_mp3(album / "01.mp3", {"TIT2": "One"})
            two = mf.write_mp3(album / "02.mp3", {"TIT2": "Two"})
            other = ToolLayout(
                tool_name="tagsmith-art",
                run_folder_name=".tagsmith-art",
                is_track_name=lambda n: n.endswith(".mp3"),
                lock_folder_name=".tagsmith",
            )
            run_dir, manifest = tb.back_up_tracks(
                album,
                (one, two),
                frozenset({two}),
                "d" * 64,
                datetime(2026, 12, 14, tzinfo=UTC),
                layout=other,
            )
            self.assertEqual(run_dir.parent, album / ".tagsmith-art")
            self.assertIsNone(manifest.tracks[0].before)
            self.assertIsNotNone(manifest.tracks[1].before)
            self.assertEqual(manifest.rules_digest, "d" * 64)
            self.assertFalse((album / ".tagsmith").exists())
