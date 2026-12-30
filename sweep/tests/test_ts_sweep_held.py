"""A sweep kind may hold a no-change album back unrecorded, so a later sweep retries it."""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from mutagen.id3 import ID3, TIT2

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_SWEEP_ROOT / "src")]

import ts_sweep_located  # noqa: E402, F401 - puts album and shared libraries on sys.path
import ak_sweep_child  # noqa: E402 - on sys.path through ts_sweep_located
import ts_sweep_child  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_ledger  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_run  # noqa: E402 - follows sys.path bootstrap

#: Minimal valid MPEG audio frame payload for synthetic MP3 test fixtures.
_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413
_NOW = datetime(2026, 12, 14, tzinfo=UTC)


class HeldBackAlbumTest(unittest.TestCase):
    def test_a_held_back_album_is_counted_and_not_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            track = library / "A" / "Clean" / "01.mp3"
            track.parent.mkdir(parents=True)
            track.write_bytes(_AUDIO)
            tags = ID3()
            tags.add(TIT2(encoding=3, text=["x"]))
            tags.save(track)
            env = {"XDG_STATE_HOME": str(root / "state"), "HOME": str(root)}
            wiring = ts_sweep_run.SweepWiring(
                run_child=ts_sweep_child.run_album_child,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ=env,
            )
            kind = dataclasses.replace(
                ts_sweep_run.TAG_KIND, held_back=lambda _album, _rules: "not yet"
            )
            seen: list[str] = []
            options = ts_sweep_run.ApplySweepOptions(library=library)
            report = ts_sweep_run.run_apply_sweep(options, wiring, seen.append, kind)
            self.assertEqual((report.skipped_held, report.skipped_clean), (1, 0))
            self.assertIn("A/Clean: not recorded clean: not yet", seen)
            text = ts_sweep_run.format_apply_sweep_text(report, prog="sweep.py")
            self.assertIn("held back 1", text)
            payload = json.loads(ts_sweep_run.format_apply_sweep_json(report))
            self.assertEqual(payload["skipped_held"], 1)
            again = ts_sweep_run.run_apply_sweep(options, wiring, seen.append, kind)
            self.assertEqual(again.skipped_done, 0)


class HeldAfterChildTest(unittest.TestCase):
    def test_a_child_that_succeeds_on_a_held_album_is_not_recorded_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            (library / "A" / "Dirty").mkdir(parents=True)
            (library / "A" / "Dirty" / "01.mp3").write_bytes(_AUDIO)
            children: list[object] = []

            def child(
                argv: object, _timeout: float, /, *, env: object = None
            ) -> ak_sweep_child.ChildResult:
                children.append(argv)
                return ak_sweep_child.ChildResult(exit_code=0)

            wiring = ts_sweep_run.SweepWiring(
                run_child=child,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ={"XDG_STATE_HOME": str(root / "state"), "HOME": str(root)},
            )
            kind = dataclasses.replace(
                ts_sweep_run.TAG_KIND,
                needs_change=lambda _album, _rules: True,
                held_back=lambda _album, _rules: "strip skipped",
            )
            seen: list[str] = []
            options = ts_sweep_run.ApplySweepOptions(library=library)
            report = ts_sweep_run.run_apply_sweep(options, wiring, seen.append, kind)
            statuses = [v.status for v in report.visited]
            self.assertEqual(statuses, [ts_sweep_ledger.VisitStatus.HELD])
            self.assertIn("A/Dirty: not recorded done: strip skipped", seen)
            self.assertFalse(report.has_errors)
            again = ts_sweep_run.run_apply_sweep(options, wiring, seen.append, kind)
            self.assertEqual((again.skipped_done, len(children)), (0, 2))

    def test_clean_ledger_error_subtracts_skipped_held_from_remaining(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            for name in ("01_Held", "02_Clean"):
                track = library / "A" / name / "01.mp3"
                track.parent.mkdir(parents=True)
                track.write_bytes(_AUDIO)
                tags = ID3()
                tags.add(TIT2(encoding=3, text=["x"]))
                tags.save(track)
            env = {"XDG_STATE_HOME": str(root / "state"), "HOME": str(root)}
            wiring = ts_sweep_run.SweepWiring(
                run_child=ts_sweep_child.run_album_child,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ=env,
            )
            kind = dataclasses.replace(
                ts_sweep_run.TAG_KIND,
                held_back=lambda album, _rules: (
                    "held" if album.name == "01_Held" else None
                ),
            )
            options = ts_sweep_run.ApplySweepOptions(library=library)
            with mock.patch.object(
                ts_sweep_ledger,
                "append_record",
                side_effect=OSError("disk full"),
            ):
                report = ts_sweep_run.run_apply_sweep(
                    options, wiring, lambda _: None, kind
                )
            self.assertEqual(report.skipped_held, 1)
            self.assertEqual(report.remaining, 1)


if __name__ == "__main__":
    unittest.main()
