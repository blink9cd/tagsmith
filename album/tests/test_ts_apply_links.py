"""Tests for symlink and `lstat` error handling in `ts_apply` and `ts_track_locator`."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ts_apply as ta  # noqa: E402 - import follows sys.path bootstrap
import ts_track_locator as tl  # noqa: E402 - import follows sys.path bootstrap

_AUDIO_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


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


class SymlinkAndLstatTests(unittest.TestCase):
    """`name_is_taken` and `_is_case_twin` use `os.lstat` and treat links conservatively."""

    def test_name_is_taken_and_case_twin_handle_symlinks_and_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "01.mp3"
            src.write_bytes(_AUDIO_FRAME)
            link = root / "link.mp3"
            _symlink_or_skip(self, link, src)
            broken = root / "broken.mp3"
            _symlink_or_skip(self, broken, root / "missing.mp3")
            self.assertTrue(ta.name_is_taken(link, src))
            self.assertTrue(ta.name_is_taken(broken, src))
            self.assertFalse(tl._is_case_twin(link, src))
            self.assertFalse(tl._is_case_twin(src, link))
            self.assertFalse(tl._is_case_twin(broken, src))
            with mock.patch("ts_apply.os.lstat", side_effect=PermissionError("denied")):
                self.assertTrue(ta.name_is_taken(root / "other.mp3", src))
            real_lstat = os.lstat

            def fail_second(path: os.PathLike[str] | str) -> os.stat_result:
                if Path(path) == src:
                    raise PermissionError("denied")
                return real_lstat(path)

            other = root / "02.mp3"
            other.write_bytes(_AUDIO_FRAME)
            with mock.patch("ts_apply.os.lstat", side_effect=fail_second):
                self.assertTrue(ta.name_is_taken(other, src))
            with mock.patch(
                "ts_track_locator.os.lstat", side_effect=PermissionError("denied")
            ):
                self.assertFalse(tl._is_case_twin(src, src))

    def test_album_defensive_branches(self) -> None:
        from datetime import UTC, datetime
        import mp3_fixtures as fx
        import run_lock
        import ts_naming_rules as tnr
        import ts_peer_runs as tp
        import ts_records as tr
        import ts_run
        import ts_tag_slice as tts
        import ts_undo as tu
        from ts_errors import ConfigError, TagSliceError

        with self.assertRaises(ConfigError):
            tnr.parse_naming_rules({"track_filename": ".mp3"})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # ts_peer_runs: invalid run_id, linked health dir, stray file in genres/
            self.assertEqual(tp.newer_genre_runs(root, "not-a-run"), ())
            genres_dir = root / ".tagsmith-health" / "genres"
            genres_dir.mkdir(parents=True)
            (genres_dir / "stray.txt").write_text("x", encoding="utf-8", newline="\n")
            self.assertEqual(tp.newer_genre_runs(root, "20261214T100000Z"), ())
            with mock.patch.object(
                tp.ak_run_folders, "is_link_or_junction", return_value=True
            ):
                self.assertEqual(tp.newer_genre_runs(root, "20261214T100000Z"), ())
            # ts_tag_slice: head/tail byte caps
            mp3 = fx.write_mp3(root / "01.mp3", {"TIT2": "One", "TENC": "Enc"})
            info = tts.scan_sections(mp3)
            with mock.patch.object(tts, "MAX_TAG_SECTION_BYTES", 1):
                with self.assertRaises(TagSliceError):
                    tts.read_head_bytes(mp3, info)
            fake_tail = tts.TagSections(0, 0, 100, False, True, False)
            with mock.patch.object(tts, "MAX_TAG_SECTION_BYTES", 1):
                with self.assertRaises(TagSliceError):
                    tts.read_tail_bytes(mp3, fake_tail)
            # ts_apply: sync_folder OSError recorded as note
            rules = fx.rules(fx.ENTRY_1A_RULES)
            import ts_inspect

            plan = ts_inspect.inspect_track(mp3, rules)
            before = fx.before_for(mp3)
            with mock.patch.object(
                ta.ak_files, "sync_folder", side_effect=OSError("sync boom")
            ):
                outcome = ta.apply_track(mp3, plan, before)
            self.assertIs(outcome.status, tr.OutcomeStatus.CHANGED)
            self.assertTrue(
                any("folder sync failed" in c for c in outcome.consistency_changes)
            )
            # ts_undo: _sync_folder_note OSError & _move_back race
            with mock.patch.object(
                tu.ak_files, "sync_folder", side_effect=OSError("sync fail")
            ):
                self.assertIn("folder sync failed", tu._sync_folder_note(root) or "")
            entry = tr.ManifestTrack(path="orig.mp3", before=before)
            with (
                mock.patch.object(tu, "name_is_taken", side_effect=[False, True]),
                mock.patch.object(tu, "_restore_bytes", return_value=(True, None)),
                self.assertRaises(tu.TrackRefusedError),
            ):
                tu._move_back(root, root, entry, "01.mp3")
            # ts_run: becomes clean before lock acquired
            album = root / "alb"
            clean_mp3 = fx.write_mp3(album / "01.mp3", {"TIT2": "One", "TENC": "Enc"})
            real_inspect = ts_run._inspect_selected
            calls = 0

            def clean_second(
                alb: Path,
                found: ts_run.ak_album.Discovery,
                trk: Path | None,
                r: ts_run.Rules,
            ) -> tuple[tuple[Path, ...], ts_inspect.AlbumPlan]:
                nonlocal calls
                calls += 1
                if calls == 2:
                    return (
                        (clean_mp3,),
                        ts_inspect.AlbumPlan(
                            alb,
                            (ts_inspect.TrackPlan(clean_mp3, (), ()),),
                            ts_inspect.AlbumConsistencyPlan(()),
                        ),
                    )
                return real_inspect(alb, found, trk, r)

            with mock.patch.object(ts_run, "_inspect_selected", clean_second):
                rep = ts_run.apply_album(
                    album,
                    rules,
                    dry_run=False,
                    acquire_lock=run_lock.acquire,
                    started=datetime(2026, 12, 15, tzinfo=UTC),
                )
            self.assertIsNone(rep.run_id)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
