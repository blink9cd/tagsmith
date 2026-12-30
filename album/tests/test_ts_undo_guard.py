"""Undo never overwrites a track changed after its tag run (the changed-since guard).

Every run here goes through `ts_run.apply_album` with parsed rules, so no rules file
is read and nothing outside the temporary folders is touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import album as album_cli  # noqa: E402 - import follows src sys.path bootstrap
import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
from mutagen.id3 import TIT2  # noqa: E402 - mutagen is a project dependency
import run_lock  # noqa: E402 - on sys.path through ts_located
import ak_exit  # noqa: E402 - on sys.path through ts_located
import ak_run_folders  # noqa: E402 - on sys.path through ts_located
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_hashes as th  # noqa: E402 - import follows src sys.path bootstrap
import ts_layout as tl  # noqa: E402 - import follows src sys.path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows src sys.path bootstrap
import ts_modes as tmod  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_report as trep  # noqa: E402 - import follows src sys.path bootstrap
import ts_run as trun  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as tts  # noqa: E402 - import follows src sys.path bootstrap
import ts_undo as tu  # noqa: E402 - import follows src sys.path bootstrap

#: Fixed UTC timestamp for deterministic run IDs.
_NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
#: The name the full-fix rules give the badly named legacy track.
_RENAMED = "01 - Artist - Song One.mp3"
_NAMES = ("01.mp3", "02.mp3")


def _apply(album: Path, rules: str = fx.ENTRY_1A_RULES) -> trun.ApplyReport:
    """Apply *rules* to *album* through the real orchestrator."""
    return trun.apply_album(
        album,
        fx.rules(rules),
        dry_run=False,
        acquire_lock=run_lock.acquire,
        started=_NOW,
    )


def _run_dir(album: Path) -> Path:
    """The album's newest tag run folder."""
    return ak_run_folders.select_run(album, None, tl.TAGSMITH_LAYOUT)


def _undo(album: Path) -> tu.UndoReport:
    """Undo the album's one run, as `--mode undo` does."""
    run_dir = _run_dir(album)
    return tu.undo_run(album, run_dir, tm.read_manifest(run_dir), newest=True)


def _edit(path: Path) -> None:
    """Retag *path* by hand, as a tag editor would after the run."""
    id3 = fx.load_id3(path)
    id3.delall("TIT2")
    id3.add(TIT2(encoding=3, text=["Edited later"]))
    id3.save(path, v2_version=4)


def _snapshot(album: Path) -> dict[str, bytes]:
    """Every track's bytes by name."""
    return {p.name: p.read_bytes() for p in sorted(album.glob("*.mp3"))}


def _legacy_album(album: Path) -> None:
    """One badly named ID3v2.3 track the full-fix rules retag and rename."""
    fx.write_mp3(
        album / "1.mp3",
        {"TIT2": "song one", "TPE1": "Artist", "TALB": "Album", "TRCK": "1"},
        v2_version=3,
    )


class _Base(unittest.TestCase):
    """A temporary album of two tracks the Entry 1A rules change."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name) / "Artist" / "Album"
        for name in _NAMES:
            fx.write_mp3(self.album / name, {"TIT2": name, "TENC": "Encoder"})
        self.before = _snapshot(self.album)


class ChangedSinceTest(_Base):
    """A hand edit after the run is held; the other tracks restore."""

    def test_an_edited_track_is_held_until_the_edit_is_reverted(self) -> None:
        _apply(self.album)
        after = _snapshot(self.album)
        _edit(self.album / "01.mp3")
        edited = (self.album / "01.mp3").read_bytes()
        report = _undo(self.album)
        self.assertEqual((self.album / "01.mp3").read_bytes(), edited)
        self.assertEqual((self.album / "02.mp3").read_bytes(), self.before["02.mp3"])
        held = report.results[0]
        self.assertEqual(held.status, tu.UndoStatus.ERROR)
        self.assertEqual(held.error, f"01.mp3: {th.HELD_MESSAGE}")
        self.assertFalse(report.predates_check)
        manifest = tm.read_manifest(_run_dir(self.album))
        self.assertEqual([t.undone for t in manifest.tracks], [False, True])
        self.assertIsNot(manifest.state, tr.RunState.UNDONE)
        (self.album / "01.mp3").write_bytes(after["01.mp3"])
        again = _undo(self.album)
        self.assertFalse(again.has_errors)
        self.assertEqual(_snapshot(self.album), self.before)
        self.assertIs(tm.read_manifest(_run_dir(self.album)).state, tr.RunState.UNDONE)

    def test_the_report_text_does_not_claim_the_run_predates_the_check(self) -> None:
        _apply(self.album)
        text = trep.format_undo_text(_undo(self.album), album=self.album, prog="x")
        self.assertNotIn("predates", text)

    def test_an_audio_change_is_refused_as_an_audio_change(self) -> None:
        _apply(self.album)
        tags = (self.album / "01.mp3").read_bytes()[: -len(fx.AUDIO_FRAME)]
        other_audio = fx.AUDIO_FRAME[:4] + bytes([1]) * (len(fx.AUDIO_FRAME) - 4)
        (self.album / "01.mp3").write_bytes(tags + other_audio)
        report = _undo(self.album)
        self.assertIn("audio payload changed", report.results[0].error or "")
        self.assertNotIn(th.HELD_MESSAGE, report.results[0].error or "")

    def test_a_renamed_and_retagged_track_is_held(self) -> None:
        album = Path(self._tmp.name) / "Legacy"
        _legacy_album(album)
        _apply(album, fx.FULL_FIX_RULES)
        self.assertTrue((album / _RENAMED).is_file())
        _edit(album / _RENAMED)
        edited = (album / _RENAMED).read_bytes()
        report = _undo(album)
        self.assertEqual(report.results[0].error, f"1.mp3: {th.HELD_MESSAGE}")
        self.assertEqual((album / _RENAMED).read_bytes(), edited)
        self.assertFalse((album / "1.mp3").exists())

    def test_a_renamed_track_left_alone_is_restored(self) -> None:
        album = Path(self._tmp.name) / "Legacy"
        _legacy_album(album)
        original = (album / "1.mp3").read_bytes()
        _apply(album, fx.FULL_FIX_RULES)
        report = _undo(album)
        self.assertFalse(report.has_errors)
        self.assertEqual(_snapshot(album), {"1.mp3": original})


class RecordingTest(_Base):
    """Apply records each written track's hash before its replace, or stops."""

    def test_every_written_track_has_its_after_hash_recorded(self) -> None:
        _apply(self.album)
        record = th.read_record(_run_dir(self.album))
        assert record is not None
        self.assertEqual(sorted(record), list(_NAMES))
        for name in _NAMES:
            digests = tts.slice_mp3(self.album / name)
            self.assertEqual(record[name], digests.file_sha256)

    def test_a_failure_at_the_replace_after_recording_undoes_cleanly(self) -> None:
        real = ta.os.replace

        def dying(src: Any, dst: Any) -> None:
            if str(dst).endswith("01.mp3"):
                raise OSError("killed at the replace")
            real(src, dst)

        with mock.patch.object(ta.os, "replace", dying):
            report = _apply(self.album)
        self.assertEqual(report.outcomes[0][1].status, tr.OutcomeStatus.ERROR)
        self.assertIn("01.mp3", th.read_record(_run_dir(self.album)) or {})
        self.assertEqual((self.album / "01.mp3").read_bytes(), self.before["01.mp3"])
        undo = _undo(self.album)
        self.assertFalse(undo.has_errors)
        self.assertEqual(_snapshot(self.album), self.before)

    def test_a_failing_recorder_stops_the_run_with_the_track_untouched(self) -> None:
        broken = th.HashRecordError("cannot record 01.mp3's hash")
        with mock.patch.object(th, "record_after", side_effect=broken):
            report = _apply(self.album)
        self.assertIn("cannot record", report.record_error or "")
        self.assertEqual(report.outcomes, ())
        self.assertEqual(report.not_reached, _NAMES)
        self.assertEqual(_snapshot(self.album), self.before)

    def test_a_record_that_cannot_be_started_stops_the_run(self) -> None:
        real = th.ak_files.write_confirmed

        def full(path: Path, data: bytes) -> None:
            if path.name == th.HASHES_FILE:
                raise OSError("full")
            real(path, data)

        with mock.patch.object(th.ak_files, "write_confirmed", full):
            report = _apply(self.album)
        self.assertIn("full", report.record_error or "")
        self.assertEqual(report.not_reached, _NAMES)
        self.assertEqual(_snapshot(self.album), self.before)

    def test_new_bytes_that_cannot_be_hashed_stop_the_run(self) -> None:
        with mock.patch.object(th, "file_digests", return_value=None):
            report = _apply(self.album)
        self.assertIn("01.mp3", report.record_error or "")
        self.assertEqual(_snapshot(self.album), self.before)

    def test_a_write_with_nothing_left_to_change_records_nothing(self) -> None:
        plan = mock.Mock(needs_change=True, consistency=None, removed_keys=())
        plan.changed_checks = ()
        seen: list[Path] = []
        outcome = ta.apply_track(
            self.album / "02.mp3",
            plan,
            fx.before_for(self.album / "02.mp3"),
            before_replace=seen.append,
        )
        self.assertIs(outcome.status, tr.OutcomeStatus.UNCHANGED)
        self.assertEqual(seen, [])


class ExitCodeTest(_Base):
    """The CLI maps a hash that cannot be recorded to exit 3, as any record error."""

    def test_a_hash_record_error_exits_3(self) -> None:
        root = Path(self._tmp.name)
        rules = root / "rules.toml"
        rules.write_text(fx.ENTRY_1A_RULES, encoding="utf-8", newline="\n")
        wiring = tmod.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ={
                "HOME": str(root),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_STATE_HOME": str(root / "state"),
            },
        )
        argv = ["--album", str(self.album), "--mode", "apply", "--rules", str(rules)]
        broken = th.HashRecordError("cannot record 01.mp3's hash")
        err = io.StringIO()
        with (
            mock.patch.object(th, "record_after", side_effect=broken),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            code = album_cli.main(argv, wiring=wiring)
        self.assertEqual(code, ak_exit.EXIT_RECORD_NOT_WRITTEN)
        self.assertIn("cannot record", err.getvalue())
        self.assertEqual(_snapshot(self.album), self.before)


class OldAndDamagedRecordTest(_Base):
    """A run with no record undoes as before; a damaged record holds written tracks."""

    def test_a_run_from_before_the_check_undoes_as_it_always_did(self) -> None:
        _apply(self.album)
        (_run_dir(self.album) / th.HASHES_FILE).unlink()
        _edit(self.album / "01.mp3")
        report = _undo(self.album)
        self.assertTrue(report.predates_check)
        self.assertFalse(report.has_errors)
        self.assertEqual(_snapshot(self.album), self.before)
        text = trep.format_undo_text(report, album=self.album, prog="x")
        self.assertIn("this run predates the changed-since check", text.splitlines())
        doc = json.loads(trep.format_undo_json(report, album=self.album))
        self.assertTrue(doc["predates_check"])

    def _damaged(self, content: str) -> tu.UndoReport:
        _apply(self.album)
        after = _snapshot(self.album)
        (_run_dir(self.album) / th.HASHES_FILE).write_text(
            content, encoding="utf-8", newline="\n"
        )
        report = _undo(self.album)
        self.assertEqual(_snapshot(self.album), after)
        self.assertFalse(report.predates_check)
        return report

    def test_a_corrupt_record_holds_every_written_track(self) -> None:
        report = self._damaged("[1]")
        self.assertEqual(report.error_count, len(_NAMES))

    def test_an_unknown_schema_holds_every_written_track(self) -> None:
        report = self._damaged('{"schema": 99, "after": {}}')
        self.assertEqual(report.error_count, len(_NAMES))

    def test_a_record_missing_one_track_holds_that_track(self) -> None:
        _apply(self.album)
        run_dir = _run_dir(self.album)
        record = th.read_record(run_dir) or {}
        del record["02.mp3"]
        doc = {"schema": 1, "after": record}
        (run_dir / th.HASHES_FILE).write_text(
            json.dumps(doc), encoding="utf-8", newline="\n"
        )
        report = _undo(self.album)
        self.assertEqual(
            [r.status for r in report.results],
            [tu.UndoStatus.UNDONE, tu.UndoStatus.ERROR],
        )

    def test_a_record_that_cannot_be_read_holds_the_tracks(self) -> None:
        run_dir = Path(self._tmp.name) / "run"
        run_dir.mkdir()
        self.assertIsNone(th.read_record(run_dir))
        self.assertEqual(th.read_after(run_dir), {})
        (run_dir / th.HASHES_FILE).mkdir()
        self.assertEqual(th.read_record(run_dir), {})

    def test_strict_schema_types_and_bounds_in_read_record(self) -> None:
        run_dir = Path(self._tmp.name) / "strict_run"
        run_dir.mkdir()
        hashes_path = run_dir / th.HASHES_FILE
        for bad in (
            '{"schema": true, "after": {}}',
            '{"schema": 1.0, "after": {}}',
            '{"schema": 1, "after": []}',
            '{"schema": 1, "after": {"01.mp3": 123}}',
            "[" * 100_000,
        ):
            hashes_path.write_text(bad, encoding="utf-8", newline="\n")
            self.assertEqual(th.read_record(run_dir), {})
        hashes_path.write_text(
            '{"schema": 1, "after": {}}', encoding="utf-8", newline="\n"
        )
        with mock.patch.object(th, "MAX_HASHES_BYTES", 4):
            self.assertEqual(th.read_record(run_dir), {})


if __name__ == "__main__":
    unittest.main()
