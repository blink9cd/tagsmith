"""Tests for `tis_apply`: opt-in safety gate, offline apply, auto-pick filtering."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _SWEEP_ROOT.parent / "album" / "tests"
for _path in (str(_SWEEP_ROOT / "src"), str(_ALBUM_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import tis_located  # noqa: E402, F401 - puts identify, sweep, album, shared libs on path
import ik_models  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_proposal  # noqa: E402
import tis_apply  # noqa: E402
import tis_report  # noqa: E402
import ts_sweep_ledger  # noqa: E402
from ak_sweep_run import StopReason  # noqa: E402
from ts_errors import ConfigError  # noqa: E402

_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_MBID_WIN = "11111111-1111-1111-1111-111111111111"
_MBID_AMB = "22222222-2222-2222-2222-222222222222"
_REC_WIN = "99999999-1111-1111-1111-111111111111"


def _make_release(
    mbid: str, title: str, track_count: int = 1
) -> ik_models.ReleaseCandidate:
    tracks = tuple(
        ik_models.ReleaseTrack(
            position=i,
            disc_number=1,
            title=f"{title} Track {i}",
            artist="Verified Artist",
            duration_seconds=180.0,
            recording_id=_REC_WIN,
            track_id="88888888-1111-1111-1111-111111111111",
            artist_id="77777777-1111-1111-1111-111111111111",
        )
        for i in range(1, track_count + 1)
    )
    return ik_models.ReleaseCandidate(
        mbid=mbid,
        title=title,
        artist="Verified Artist",
        date="2025-01-01",
        country="US",
        media_format="CD",
        status="Official",
        track_count=track_count,
        disc_count=1,
        tracks=tracks,
        score=0.96,
        release_group_id="66666666-1111-1111-1111-111111111111",
    )


def _write_album_with_proposal(
    library: Path,
    artist: str,
    album: str,
    *,
    release: ik_models.ReleaseCandidate,
    auto_pick_mbid: str | None,
    selected_index: int = 0,
    extra_candidates: tuple[ik_models.ReleaseCandidate, ...] = (),
) -> tuple[Path, Path]:
    folder = library / artist / album
    track = mf.write_mp3(
        folder / "01.mp3",
        {"TIT2": "Old Title", "TPE1": artist, "TALB": album, "TRCK": "1"},
    )
    cands = (*extra_candidates, release)
    proposal = ti_proposal.IdentifyProposal(
        selected_index=selected_index,
        auto_pick_mbid=auto_pick_mbid,
        candidates=cands,
        probes=(ik_models.TrackProbe(path="01.mp3", track_number=1),),
    )
    ti_proposal.save_proposal(folder, proposal)
    return folder, track


class TisApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.library = self.root / "Music"
        self.library.mkdir()
        self.env = {
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }
        self.wiring = tis_apply.ApplySweepWiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ=self.env,
            version="0.1.0",
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_apply_sweep_requires_opt_in_and_runs_offline(self) -> None:
        winner, winner_track = _write_album_with_proposal(
            self.library,
            "Band A",
            "Clear Winner",
            release=_make_release(_MBID_WIN, "Winner Album"),
            auto_pick_mbid=_MBID_WIN,
            selected_index=0,
            extra_candidates=(_make_release(_MBID_AMB, "Wrong First Candidate"),),
        )
        ambiguous, amb_track = _write_album_with_proposal(
            self.library,
            "Band B",
            "Ambiguous",
            release=_make_release(_MBID_AMB, "Maybe Album"),
            auto_pick_mbid=None,
        )
        no_prop = self.library / "Band C" / "No Proposal"
        mf.write_mp3(no_prop / "01.mp3", {"TIT2": "Untouched"})

        winner_before = winner_track.read_bytes()
        amb_before = amb_track.read_bytes()

        # Without [identify].auto_apply = true or --auto-apply, apply refuses.
        opts_default = tis_apply.ApplySweepOptions(library=self.library)
        with self.assertRaises(ConfigError):
            tis_apply.run_apply_sweep(opts_default, self.wiring, lambda _s: None)
        self.assertEqual(winner_track.read_bytes(), winner_before)

        # Dry run with --auto-apply previews clear winner without touching disk.
        opts_dry = tis_apply.ApplySweepOptions(
            library=self.library, auto_apply=True, dry_run=True
        )
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("net!")):
            dry_report = tis_apply.run_apply_sweep(
                opts_dry, self.wiring, lambda _s: None
            )
        self.assertEqual(dry_report.stop, StopReason.FINISHED)
        self.assertEqual(len(dry_report.visited), 1)
        self.assertEqual(dry_report.skipped_ambiguous, 1)
        self.assertEqual(dry_report.skipped_no_proposal, 1)
        self.assertEqual(winner_track.read_bytes(), winner_before)
        self.assertTrue(ti_proposal.proposal_dir(winner).is_dir())

        # Real apply with --auto-apply writes ONLY the auto_pick_mbid candidate offline.
        changed_list = self.root / "changed.txt"
        opts_apply = tis_apply.ApplySweepOptions(
            library=self.library,
            auto_apply=True,
            changed_list=changed_list,
        )
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("net!")):
            applied = tis_apply.run_apply_sweep(
                opts_apply, self.wiring, lambda _s: None
            )
        self.assertEqual(applied.stop, StopReason.FINISHED)
        self.assertFalse(applied.has_errors)
        self.assertEqual(len(applied.visited), 1)
        self.assertEqual(applied.visited[0].album, "Band A/Clear Winner")
        self.assertEqual(applied.skipped_ambiguous, 1)
        self.assertEqual(applied.skipped_no_proposal, 1)
        self.assertEqual(mf.text_of(winner_track, "TALB"), ["Winner Album"])
        self.assertEqual(mf.text_of(winner_track, "TIT2"), ["Winner Album Track 1"])
        self.assertFalse(ti_proposal.proposal_dir(winner).exists())
        self.assertEqual(amb_track.read_bytes(), amb_before)
        self.assertTrue(ti_proposal.proposal_dir(ambiguous).is_dir())
        self.assertEqual(
            changed_list.read_text(encoding="utf-8").strip(),
            str(winner_track.resolve()),
        )

        # Resume skips the already-applied album.
        resumed = tis_apply.run_apply_sweep(opts_apply, self.wiring, lambda _s: None)
        self.assertEqual(resumed.skipped_done, 1)
        self.assertEqual(len(resumed.visited), 0)

        # Enabled via [identify].auto_apply = true in rules.toml works without flag.
        rules = self.root / "rules.toml"
        rules.write_text(
            "schema = 1\n\n[identify]\nauto_apply = true\n",
            encoding="utf-8",
            newline="\n",
        )
        by_rules = tis_apply.run_apply_sweep(
            tis_apply.ApplySweepOptions(library=self.library, rules_path=rules),
            self.wiring,
            lambda _s: None,
        )
        self.assertEqual(by_rules.stop, StopReason.FINISHED)
        self.assertEqual(by_rules.skipped_ambiguous, 1)

        text = tis_report.format_apply_text(applied, prog="tagsmith identify-sweep")
        self.assertIn("Band A/Clear Winner", text)
        doc = json.loads(tis_report.format_apply_json(applied))
        self.assertEqual(doc["mode"], "apply")
        self.assertEqual(doc["skipped_ambiguous"], 1)

    def test_apply_handles_missing_candidate_mismatch_corrupt_and_limits(self) -> None:
        # auto_pick_mbid absent from candidates -> FAILED
        _write_album_with_proposal(
            self.library,
            "Band A",
            "Ghost Pick",
            release=_make_release(_MBID_WIN, "Win"),
            auto_pick_mbid="ffffffff-ffff-ffff-ffff-ffffffffffff",
        )
        # Track count mismatch -> FAILED (refused)
        _write_album_with_proposal(
            self.library,
            "Band B",
            "Mismatch",
            release=_make_release(_MBID_WIN, "Two Tracks", track_count=2),
            auto_pick_mbid=_MBID_WIN,
        )
        # Corrupt proposal.json -> FAILED
        corrupt = self.library / "Band C" / "Corrupt"
        mf.write_mp3(corrupt / "01.mp3", {"TIT2": "X"})
        pdir = ti_proposal.proposal_dir(corrupt)
        pdir.mkdir(parents=True)
        (pdir / ti_proposal.PROPOSAL_RECORD).write_bytes(("{bad").encode("utf-8"))

        # Linked album (ordered before failing albums so stop_after=2 still sees it)
        linked = self.library / "Band A0" / "Linked"
        mf.write_mp3(linked / "01.mp3", {"TIT2": "X"})

        real_linked = tis_apply.ak_sweep_run.linked_now
        with mock.patch.object(
            tis_apply.ak_sweep_run,
            "linked_now",
            side_effect=lambda alb, lib: (
                True if alb == linked else real_linked(alb, lib)
            ),
        ):
            rep = tis_apply.run_apply_sweep(
                tis_apply.ApplySweepOptions(
                    library=self.library, auto_apply=True, stop_after=2
                ),
                self.wiring,
                lambda _s: None,
            )
        self.assertEqual(rep.stop, StopReason.REFUSALS)
        self.assertTrue(rep.has_errors)
        self.assertEqual(len(rep.visited), 2)
        self.assertEqual(rep.skipped_linked, 1)

        # Ledger error -> StopReason.LEDGER
        with mock.patch.object(
            ts_sweep_ledger, "append_record", side_effect=OSError("ro")
        ):
            led_err = tis_apply.run_apply_sweep(
                tis_apply.ApplySweepOptions(
                    library=self.library, auto_apply=True, restart=True
                ),
                self.wiring,
                lambda _s: None,
            )
        self.assertEqual(led_err.stop, StopReason.LEDGER)

    def test_apply_edge_branches_for_full_coverage(self) -> None:
        import ti_apply
        import tis_ledger
        from ts_records import OutcomeStatus, TrackOutcome

        # _offline_fetch always refuses network access.
        with self.assertRaises(tis_apply.ik_clients.IdentifyClientError):
            tis_apply._offline_fetch("https://example.invalid", 1.0, {})

        rel = _make_release(_MBID_WIN, "One")
        a1, _ = _write_album_with_proposal(
            self.library, "Band A", "One", release=rel, auto_pick_mbid=_MBID_WIN
        )
        a2, _ = _write_album_with_proposal(
            self.library, "Band B", "Two", release=rel, auto_pick_mbid=_MBID_WIN
        )
        empty_prop = self.library / "Band C" / "EmptyProp"
        mf.write_mp3(empty_prop / "01.mp3", {"TIT2": "X"})
        ti_proposal.proposal_dir(empty_prop).mkdir(parents=True)

        ledger = tis_ledger.ledger_path(self.library, self.env)
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text("{not-json\n", encoding="utf-8", newline="\n")
        notes: list[str] = []

        def run(**kw: object) -> tis_apply.ApplySweepReport:
            opts = tis_apply.ApplySweepOptions(
                library=self.library,
                auto_apply=True,
                **kw,  # type: ignore[arg-type]
            )
            return tis_apply.run_apply_sweep(opts, self.wiring, notes.append)

        self.assertEqual(run(dry_run=True, restart=True).skipped_no_proposal, 1)

        locked = self.library / "Locked"
        locked.mkdir()
        real_iterdir = Path.iterdir
        sleeps: list[float] = []

        def fake_iterdir(path: Path) -> object:
            if path == locked:
                raise PermissionError(13, "denied", str(path))
            return real_iterdir(path)

        with mock.patch.object(Path, "iterdir", fake_iterdir):
            self.assertEqual(run(limit=1).stop, StopReason.LIMIT)
        self.assertTrue(any("Locked" in n for n in notes))
        self.assertTrue(any("ledger warning" in n for n in notes))

        _write_album_with_proposal(
            self.library, "Band A", "One", release=rel, auto_pick_mbid=_MBID_WIN
        )

        def _sleep_interrupt(seconds: float) -> None:
            sleeps.append(seconds)
            raise KeyboardInterrupt

        pause_wiring = tis_apply.ApplySweepWiring(
            run_lock.acquire,
            lambda: _NOW,
            self.env,
            "0.1.0",
            lambda: 0.0,
            _sleep_interrupt,
        )
        with mock.patch.object(
            tis_apply.ak_changed,
            "write_changed_list",
            return_value=("disk full", False),
        ):
            paused = tis_apply.run_apply_sweep(
                tis_apply.ApplySweepOptions(
                    library=self.library,
                    auto_apply=True,
                    restart=True,
                    pause_seconds=1.5,
                    changed_list=self.root / "c.txt",
                ),
                pause_wiring,
                notes.append,
            )
        self.assertEqual(
            (paused.stop, paused.changed_list_error, sleeps),
            (StopReason.INTERRUPTED, "disk full", [1.5]),
        )

        bad_dir = ti_proposal.proposal_dir(a2)
        (bad_dir / ti_proposal.PROPOSAL_RECORD).write_bytes(("{bad").encode("utf-8"))
        self.assertTrue(run(restart=True).has_errors)

        _write_album_with_proposal(
            self.library, "Band A", "One", release=rel, auto_pick_mbid=_MBID_WIN
        )
        _write_album_with_proposal(
            self.library, "Band B", "Two", release=rel, auto_pick_mbid=_MBID_WIN
        )
        with mock.patch.object(ti_apply, "apply_release", side_effect=OSError("io")):
            self.assertTrue(run(restart=True).has_errors)

        for fake_rep, expected in (
            (
                ti_apply.IdentifyApplyReport(
                    a1, "r1", False, rel, (), interrupted=True
                ),
                StopReason.INTERRUPTED,
            ),
            (
                ti_apply.IdentifyApplyReport(
                    a1, "r1", False, rel, (), record_error="rec"
                ),
                StopReason.LIMIT,
            ),
            (
                ti_apply.IdentifyApplyReport(
                    a1,
                    "r1",
                    False,
                    rel,
                    (("01.mp3", TrackOutcome(OutcomeStatus.ERROR, error="bad")),),
                ),
                StopReason.LIMIT,
            ),
        ):
            with mock.patch.object(ti_apply, "apply_release", return_value=fake_rep):
                self.assertEqual(run(restart=True, limit=1).stop, expected)

        with mock.patch.object(
            tis_apply.ak_sweep_base,
            "finished_despite_ctrl_c",
            return_value=(None, True),
        ):
            self.assertEqual(run(restart=True).stop, StopReason.INTERRUPTED)

        with mock.patch.object(
            tis_apply, "_visit_candidate", side_effect=KeyboardInterrupt
        ):
            self.assertEqual(run(restart=True).stop, StopReason.INTERRUPTED)

        empty_rep = tis_apply.ApplySweepReport(
            self.library,
            False,
            "d",
            ledger,
            0,
            0,
            0,
            0,
            0,
            (),
            (),
            0,
            StopReason.FINISHED,
            (),
        )
        self.assertIn(
            "0 albums visited", tis_report.format_apply_text(empty_rep, prog="p")
        )

    def test_changed_list_ctrl_c_stops_and_later_success_clears_error(self) -> None:
        rel = _make_release(_MBID_WIN, "One")
        _write_album_with_proposal(
            self.library, "Band A", "One", release=rel, auto_pick_mbid=_MBID_WIN
        )
        _write_album_with_proposal(
            self.library, "Band B", "Two", release=rel, auto_pick_mbid=_MBID_WIN
        )
        opts = tis_apply.ApplySweepOptions(
            library=self.library,
            auto_apply=True,
            restart=True,
            changed_list=self.root / "c.txt",
        )
        # Initial write interrupted -> stops immediately without visiting any album.
        with mock.patch.object(
            tis_apply.ak_changed, "write_changed_list", return_value=(None, True)
        ):
            init_int = tis_apply.run_apply_sweep(opts, self.wiring, lambda _s: None)
        self.assertEqual(
            (init_int.stop, init_int.visited), (StopReason.INTERRUPTED, ())
        )

        # First write fails, second write succeeds -> changed_list_error cleared to None,
        # and late Ctrl-C on album 1 stops before visiting album 2.
        calls = iter([("disk full", False), (None, True)])
        with mock.patch.object(
            tis_apply.ak_changed,
            "write_changed_list",
            side_effect=lambda *_a: next(calls),
        ):
            mid_int = tis_apply.run_apply_sweep(opts, self.wiring, lambda _s: None)
        self.assertEqual(mid_int.stop, StopReason.INTERRUPTED)
        self.assertIsNone(mid_int.changed_list_error)
        self.assertEqual(len(mid_int.visited), 1)


if __name__ == "__main__":
    unittest.main()
