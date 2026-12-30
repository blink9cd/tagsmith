"""Unit tests for sweep ledger codec (`ts_sweep_ledger`) and child argv builder."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_SRC = _SWEEP_ROOT.parent / "album" / "src"
for _entry in (str(_SWEEP_ROOT / "src"), str(_ALBUM_SRC)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import ts_sweep_located  # noqa: E402, F401 - puts album and shared libraries on sys.path
import ak_sweep_ledger  # noqa: E402 - follows sys.path bootstrap
import run_lock  # noqa: E402 - follows sys.path bootstrap
import ts_manifest  # noqa: E402 - follows sys.path bootstrap
import ts_records  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_accept  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_child  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_ledger  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_run  # noqa: E402 - follows sys.path bootstrap


class SweepLedgerTest(unittest.TestCase):
    """Verify JSONL ledger round-trip, validation, clearing, and digest invalidation."""

    def test_round_trip_clear_and_completed_albums_with_rules_digest(self) -> None:
        digest_a = "a" * 64
        digest_b = "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            rec_ok = ts_sweep_ledger.VisitRecord(
                album="Artist/One",
                status=ts_sweep_ledger.VisitStatus.OK,
                rules_digest=digest_a,
                run_id="20261213-180000",
                changed=2,
                unchanged=1,
                errors=0,
                exit_code=0,
                recorded_at="2026-12-13T18:00:00Z",
            )
            rec_clean = ts_sweep_ledger.VisitRecord(
                album="Artist/Two",
                status=ts_sweep_ledger.VisitStatus.CLEAN,
                rules_digest=digest_a,
                recorded_at="2026-12-13T18:00:01Z",
            )
            rec_err = ts_sweep_ledger.VisitRecord(
                album="Artist/Three",
                status=ts_sweep_ledger.VisitStatus.TRACK_ERRORS,
                rules_digest=digest_a,
                errors=1,
                exit_code=1,
                recorded_at="2026-12-13T18:00:02Z",
            )
            ts_sweep_ledger.append_record(path, rec_ok)
            ts_sweep_ledger.append_record(path, rec_clean)
            ts_sweep_ledger.append_record(path, rec_err)

            records, problems = ts_sweep_ledger.read_ledger(path)
            self.assertEqual(problems, ())
            self.assertEqual(records, (rec_ok, rec_clean, rec_err))

            done_a = ts_sweep_ledger.completed_albums(records, digest_a)
            self.assertEqual(done_a, frozenset({"Artist/One", "Artist/Two"}))
            done_b = ts_sweep_ledger.completed_albums(records, digest_b)
            self.assertEqual(done_b, frozenset())

            ts_sweep_ledger.clear_ledger(path)
            cleared_records, cleared_problems = ts_sweep_ledger.read_ledger(path)
            self.assertEqual(cleared_records, ())
            self.assertEqual(cleared_problems, ())

    def test_decode_rejects_bad_schema_and_non_object(self) -> None:
        with self.assertRaises(ak_sweep_ledger.LedgerLineError):
            ts_sweep_ledger.decode_record("not-json")
        with self.assertRaises(ak_sweep_ledger.LedgerLineError):
            ts_sweep_ledger.decode_record("[]")
        with self.assertRaises(ak_sweep_ledger.LedgerLineError):
            ts_sweep_ledger.decode_record(json.dumps({"schema": 99}))


class SweepChildArgvTest(unittest.TestCase):
    """Verify child argv construction for `album.py`."""

    def test_build_album_argv_minimal_and_full_flags(self) -> None:
        album = Path("/music/Artist/Album")
        minimal = ts_sweep_child.build_album_argv(album, python="python-test")
        self.assertNotIn("--rules", minimal)
        self.assertNotIn("--dry-run", minimal)
        self.assertNotIn("--changed-list", minimal)

        rules = Path("/cfg/rules.toml")
        changed = Path("/tmp/changed.list")
        argv = ts_sweep_child.build_album_argv(
            album,
            rules=rules,
            dry_run=True,
            changed_list=changed,
            python="python-test",
        )
        self.assertEqual(argv[0], "python-test")
        self.assertEqual(Path(argv[1]).name, "album.py")
        self.assertIn("--rules", argv)
        self.assertIn("--dry-run", argv)
        self.assertIn("--changed-list", argv)


class SweepTallyAndWiringTest(unittest.TestCase):
    """Verify real wiring constructors and manifest tallying."""

    def test_real_wirings_return_configured_objects(self) -> None:
        sweep_w = ts_sweep_run.real_wiring()
        self.assertIs(sweep_w.run_child, ts_sweep_child.run_album_child)
        self.assertIsNotNone(sweep_w.now())
        accept_w = ts_sweep_accept.real_accept_wiring()
        self.assertIs(accept_w.acquire_lock, run_lock.acquire)
        self.assertIsNotNone(accept_w.now())

    def test_read_manifest_tally_all_track_states_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Album"
            run_dir = album / ".tagsmith" / "20261213T180000Z"
            run_dir.mkdir(parents=True)
            manifest = ts_records.Manifest(
                run_id="20261213T180000Z",
                state=ts_records.RunState.COMPLETE,
                rules_digest="a" * 64,
                tracks=(
                    ts_records.ManifestTrack(path="01.mp3", before=None, after=None),
                    ts_records.ManifestTrack(
                        path="02.mp3",
                        before=None,
                        after=ts_records.TrackOutcome(
                            status=ts_records.OutcomeStatus.CHANGED
                        ),
                    ),
                    ts_records.ManifestTrack(
                        path="03.mp3",
                        before=None,
                        after=ts_records.TrackOutcome(
                            status=ts_records.OutcomeStatus.UNCHANGED
                        ),
                    ),
                    ts_records.ManifestTrack(
                        path="04.mp3",
                        before=None,
                        after=ts_records.TrackOutcome(
                            status=ts_records.OutcomeStatus.ERROR, error="boom"
                        ),
                    ),
                ),
            )
            ts_manifest.write_manifest(run_dir, manifest)
            messages: list[str] = []
            tally = ts_sweep_run._read_manifest_tally(
                album, "20261213T180000Z", messages.append
            )
            self.assertIsNotNone(tally)
            assert tally is not None
            self.assertEqual((tally.changed, tally.unchanged, tally.errors), (1, 1, 1))

            missing = ts_sweep_run._read_manifest_tally(
                album, "20261213T999999Z", messages.append
            )
            self.assertIsNone(missing)
            self.assertTrue(any("could not read" in msg for msg in messages))


if __name__ == "__main__":
    unittest.main()
