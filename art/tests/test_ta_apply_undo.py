"""apply then undo, end to end on real MP3 files, with every byte checked."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_proposal  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sidecar  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from ak_album import LockHeldError  # noqa: E402 - import follows the src sys.path bootstrap
from apply_case import _RULES, _Base  # noqa: E402 - beside this module
from ta_layout import previews_dir  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import ArtError  # noqa: E402
from ts_errors import PeerRunNewerError  # noqa: E402 - import follows the src sys.path bootstrap
import ts_manifest  # noqa: E402 - import follows the src sys.path bootstrap
from ts_records import Manifest, RunState  # noqa: E402 - import follows the src sys.path bootstrap
from ts_records import ManifestTrack, TrackBefore  # noqa: E402 - src sys.path bootstrap
from ts_records import OutcomeStatus  # noqa: E402 - import follows the src sys.path bootstrap


class ApplyUndoTest(_Base):
    def test_apply_then_undo_restores_every_byte(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/png", cover, "")])
        (self.album / "Folder.PNG").write_bytes(b"old sidecar")
        before = self._snapshot()
        report = self._apply()
        self.assertFalse(report.has_errors)
        self.assertIsNotNone(report.run_id)
        stripped = ta_embed.read_pictures(self.album / "01.mp3")[0][3]
        self.assertNotEqual(stripped, cover)
        manifest = self.album / ".tagsmith-art" / str(report.run_id) / "manifest.json"
        self.assertTrue(manifest.is_file())
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_changed_paths_hold_tracks_only_and_undo_lists_the_tracks_it_restored(
        self,
    ) -> None:
        old, new = af.jpeg_bytes(20, 20), af.jpeg_bytes(40, 40)
        self._mp3("01.mp3", [(3, "image/jpeg", old, "")])
        (self.album / "Folder.png").write_bytes(af.png_bytes(8, 8))
        self._propose(new)
        report = self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        self.assertEqual(
            report.changed_paths(self.album), (str(self.album / "01.mp3"),)
        )
        self.assertEqual([e.name for e in report.sidecars if e.existed], ["Folder.png"])
        self.assertFalse((self.album / "Folder.png").exists())
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertEqual(undo.changed_paths(self.album), (str(self.album / "01.mp3"),))
        self.assertTrue((self.album / "Folder.png").is_file())
        self.assertFalse((self.album / "folder.jpg").exists())

    def test_dry_run_writes_nothing_and_takes_no_lock(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        before = self._snapshot()
        report = self._apply(dry_run=True)
        self.assertIsNone(report.run_id)
        self.assertTrue(report.plan.needs_change)
        self.assertEqual(self._snapshot(), before)
        self.assertFalse((self.album / ".tagsmith").exists())

    def test_an_album_that_needs_nothing_makes_no_run(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        self._mp3("01.mp3", [(3, "image/jpeg", cover, "")])
        (self.album / "folder.jpg").write_bytes(cover)
        report = self._apply()
        self.assertIsNone(report.run_id)
        self.assertFalse(report.has_errors)
        self.assertFalse((self.album / ".tagsmith-art").exists())

    def test_a_candidate_apply_consumes_the_proposal(self) -> None:
        self._mp3("01.mp3", [])
        new = af.jpeg_bytes(40, 40)
        self._propose(new)
        report = self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        self.assertTrue(report.proposal_consumed)
        run_dir = self.album / ".tagsmith-art" / str(report.run_id)
        self.assertTrue((run_dir / "proposal" / "proposal.jpg").is_file())
        self.assertFalse((self.album / ".tagsmith-art" / ".proposal").exists())
        self.assertEqual(ta_embed.read_pictures(self.album / "01.mp3")[0][3], new)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), new)

    def test_a_missing_proposal_is_a_refusal_not_a_crash(self) -> None:
        self._mp3("01.mp3", [])
        report = self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        self.assertIn("find", report.plan.refusal or "")
        self.assertIsNone(report.run_id)

    def test_a_non_candidate_apply_leaves_a_pending_proposal(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        self._propose(af.jpeg_bytes(40, 40))
        report = self._apply()
        self.assertFalse(report.proposal_consumed)
        self.assertTrue((self.album / ".tagsmith-art" / ".proposal").is_dir())

    def test_the_tag_halfs_lock_blocks_an_art_apply(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        held = run_lock.acquire(self.album / ".tagsmith" / "lock")
        assert held is not None
        self.addCleanup(held.release)
        with self.assertRaises(LockHeldError):
            self._apply()

    def test_progress_lines_name_each_track(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        lines: list[str] = []
        ta_apply.apply_album_art(
            self.album,
            _RULES,
            ApplyOptions(),
            self.wiring,
            dry_run=False,
            progress=lines.append,
        )
        self.assertTrue(any("01.mp3" in line for line in lines))


class PreviewTest(_Base):
    def test_a_refused_plan_writes_its_previews_and_changes_no_track(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        before = self._snapshot()
        report = self._apply(ApplyOptions(square=True))
        self.assertIn("--crop", report.plan.refusal or "")
        self.assertIsNone(report.run_id)
        self.assertEqual(self._snapshot(), before)
        names = sorted(p.name for p in previews_dir(self.album).iterdir())
        self.assertEqual(names, ["proposal-center.jpg", "proposal-split.jpg"])

    def test_previews_never_replace_a_pending_proposal(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        self._propose(af.jpeg_bytes(40, 40))
        proposal_before = sorted((self.album / ".tagsmith-art" / ".proposal").iterdir())
        self._apply(ApplyOptions(square=True))
        self.assertEqual(
            sorted((self.album / ".tagsmith-art" / ".proposal").iterdir()),
            proposal_before,
        )
        self.assertEqual(ta_proposal.read_proposal(self.album) is not None, True)

    def test_a_second_refusal_replaces_the_old_previews(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "stale.png").write_bytes(b"old")
        self._apply(ApplyOptions(square=True))
        self.assertFalse((folder / "stale.png").exists())

    def test_a_folder_inside_the_previews_folder_is_left_alone(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        keep = previews_dir(self.album) / "mine"
        keep.mkdir(parents=True)
        self._apply(ApplyOptions(square=True))
        self.assertTrue(keep.is_dir())

    def test_a_dry_run_writes_no_previews(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        report = self._apply(ApplyOptions(square=True), dry_run=True)
        self.assertTrue(report.plan.previews)
        self.assertFalse(previews_dir(self.album).exists())

    def test_a_linked_previews_folder_is_refused(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        elsewhere = Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir()
        (self.album / ".tagsmith-art").mkdir()
        os.symlink(elsewhere, previews_dir(self.album))
        with self.assertRaises(ArtError):
            self._apply(ApplyOptions(square=True))
        self.assertEqual(list(elsewhere.iterdir()), [])


class SidecarSafetyTest(_Base):
    def test_a_sidecar_link_on_the_target_name_is_never_followed_or_replaced(
        self,
    ) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(20, 20), "")])
        outside = Path(self._tmp.name) / "owners.jpg"
        outside.write_bytes(b"the owner's file")
        link = self.album / "folder.jpg"
        os.symlink(outside, link)
        self._propose(af.jpeg_bytes(40, 40))
        report = self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        self.assertIn("folder.jpg", report.plan.refusal or "")
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_bytes(), b"the owner's file")
        self.assertIsNone(report.run_id)

    def test_a_missing_sidecar_is_not_written_beside_a_link(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(20, 20), "")])
        outside = Path(self._tmp.name) / "owners.png"
        outside.write_bytes(b"x")
        os.symlink(outside, self.album / "folder.png")
        report = self._apply()
        self.assertFalse(report.plan.needs_change)
        self.assertFalse((self.album / "folder.jpg").exists())


class FailureTest(_Base):
    def _two_tracks(self) -> bytes:
        cover = af.png_bytes(32, 32, text="scan")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, "image/png", cover, "")])
        return cover

    def test_a_failed_track_is_recorded_and_no_sidecar_claims_the_new_cover(
        self,
    ) -> None:
        self._two_tracks()
        real = ta_embed.embed_track
        calls: list[Path] = []

        def flaky(
            path: Path, write: ta_embed.TrackArtWrite, before: object, *rest: object
        ) -> object:
            calls.append(path)
            if len(calls) == 1:
                raise OSError("disk full")
            return real(path, write, before, *rest)  # type: ignore[arg-type]

        before = self._snapshot()
        with mock.patch.object(ta_embed, "embed_track", flaky):
            report = self._apply()
        self.assertTrue(report.has_errors)
        self.assertEqual(report.sidecars, ())
        self.assertFalse((self.album / "folder.png").exists())
        statuses = [o.status for _p, o in report.outcomes]
        self.assertEqual(statuses, [OutcomeStatus.ERROR, OutcomeStatus.CHANGED])
        self.assertEqual(
            report.changed_paths(self.album), (str(self.album / "02.mp3"),)
        )
        ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertEqual(self._snapshot(), before)

    def test_an_interrupt_between_tracks_leaves_an_undoable_record(self) -> None:
        self._two_tracks()
        real = ta_embed.embed_track
        calls: list[Path] = []

        def interrupted(
            path: Path, write: ta_embed.TrackArtWrite, before: object, *rest: object
        ) -> object:
            calls.append(path)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(path, write, before, *rest)  # type: ignore[arg-type]

        before = self._snapshot()
        with mock.patch.object(ta_embed, "embed_track", interrupted):
            report = self._apply()
        self.assertTrue(report.interrupted)
        self.assertTrue(report.has_errors)
        self.assertEqual(report.not_reached, ("02.mp3",))
        self.assertFalse((self.album / "folder.png").exists())
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_a_sidecar_that_cannot_be_backed_up_changes_no_track(self) -> None:
        self._two_tracks()
        before = self._snapshot()
        with mock.patch.object(
            ta_sidecar, "back_up_sidecars", side_effect=OSError("denied")
        ):
            report = self._apply()
        self.assertIn("denied", report.record_error or "")
        self.assertTrue(report.has_errors)
        self.assertEqual(report.not_reached, ("01.mp3", "02.mp3"))
        self.assertEqual(self._snapshot(), before)

    def test_a_sidecar_write_failure_is_reported_and_undoable(self) -> None:
        self._two_tracks()
        before = self._snapshot()
        with mock.patch.object(
            ta_sidecar, "write_sidecars", side_effect=OSError("denied")
        ):
            report = self._apply()
        self.assertIn("denied", report.sidecar_error or "")
        self.assertTrue(report.has_errors)
        self.assertFalse(report.proposal_consumed)
        ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertEqual(self._snapshot(), before)

    def test_an_interrupt_during_the_sidecar_write_is_reported(self) -> None:
        self._two_tracks()
        with mock.patch.object(
            ta_sidecar, "write_sidecars", side_effect=KeyboardInterrupt
        ):
            report = self._apply()
        self.assertTrue(report.interrupted)
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)

    def test_a_proposal_that_cannot_be_moved_still_completes_the_run(self) -> None:
        self._mp3("01.mp3", [])
        self._propose(af.jpeg_bytes(40, 40))
        with mock.patch.object(
            ta_proposal, "consume_proposal", side_effect=OSError("busy")
        ):
            report = self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        self.assertIn("busy", report.proposal_error or "")
        self.assertIsNone(report.record_error)
        self.assertFalse(report.proposal_consumed)
        self.assertTrue(report.has_errors)
        manifest = self.album / ".tagsmith-art" / str(report.run_id) / "manifest.json"
        self.assertEqual(json.loads(manifest.read_bytes())["state"], "complete")

    def test_a_failed_record_stops_the_run_after_the_first_track(self) -> None:
        self._two_tracks()
        real = ta_apply.ts_manifest.write_manifest
        writes: list[int] = []

        def failing(run_dir: Path, manifest: object) -> None:
            writes.append(1)
            if len(writes) == 2:
                raise OSError("no space")
            real(run_dir, manifest)  # type: ignore[arg-type]

        with mock.patch.object(ta_apply.ts_manifest, "write_manifest", failing):
            report = self._apply()
        self.assertIn("no space", report.record_error or "")
        self.assertEqual(report.not_reached, ("02.mp3",))
        self.assertFalse(report.proposal_consumed)

    def test_a_track_whose_backup_failed_is_not_written(self) -> None:
        self._two_tracks()
        with mock.patch.object(
            ta_apply.ts_backup.ts_tag_slice, "slice_mp3", side_effect=OSError("denied")
        ):
            report = self._apply()
        self.assertTrue(report.has_errors)
        self.assertEqual({o.status for _p, o in report.outcomes}, {OutcomeStatus.ERROR})
        self.assertEqual(report.sidecars, ())


class UndoRulesTest(_Base):
    def test_undo_refuses_when_the_tag_half_holds_a_newer_run(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        self._apply()
        newer = self.album / ".tagsmith" / "20261214T230000Z"
        newer.mkdir(parents=True)
        (newer / "manifest.json").write_text("{}", encoding="utf-8", newline="\n")
        snapshot = self._snapshot()
        with self.assertRaises(PeerRunNewerError) as raised:
            ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertIn("20261214T230000Z", str(raised.exception))
        self.assertEqual(self._snapshot(), snapshot)

    def test_undo_runs_once_the_newer_tag_run_is_undone(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        before = self._snapshot()
        self._apply()
        newer = self.album / ".tagsmith" / "20261214T230000Z"
        newer.mkdir(parents=True)
        # One track still to revert, so only the run's state says whether it is undone.
        pending = ManifestTrack("01.mp3", TrackBefore("0" * 64, "0" * 64, 0, 0))
        for state in (RunState.COMPLETE, RunState.UNDONE):
            manifest = Manifest(newer.name, state, "0" * 64, (pending,))
            ts_manifest.write_manifest(newer, manifest)
            if state is RunState.COMPLETE:
                with self.assertRaises(PeerRunNewerError):
                    ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_a_sidecar_changed_by_hand_is_an_undo_error(self) -> None:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(20, 20), "")])
        self._propose(af.jpeg_bytes(40, 40))
        self._apply(ApplyOptions(cover=ta_plan.CANDIDATE))
        (self.album / "folder.jpg").write_bytes(b"edited by hand")
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertTrue(undo.has_errors)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"edited by hand")

    def test_a_cut_short_track_undo_is_an_error(self) -> None:
        base = ta_undo.UndoReport("run", True, ())
        for cut in (
            dataclasses.replace(base, record_error="x"),
            dataclasses.replace(base, interrupted=True),
            dataclasses.replace(base, not_reached=("a",)),
        ):
            report = ta_undo.ArtUndoReport(cut, ta_sidecar.SidecarUndo((), ()))
            self.assertTrue(report.has_errors)
        clean = ta_undo.ArtUndoReport(base, ta_sidecar.SidecarUndo((), ()))
        self.assertFalse(clean.has_errors)


class ReportTest(unittest.TestCase):
    def test_has_errors_counts_each_way_a_run_goes_wrong(self) -> None:
        plan = ta_plan.ApplyPlan(Path("/a"), (), None, ())
        base = ta_apply.ArtApplyReport(Path("/a"), "r", False, plan)
        self.assertFalse(base.has_errors)
        for broken in (
            dataclasses.replace(base, record_error="x"),
            dataclasses.replace(base, interrupted=True),
            dataclasses.replace(base, not_reached=("a",)),
            dataclasses.replace(base, sidecar_error="x"),
            dataclasses.replace(base, proposal_error="x"),
        ):
            self.assertTrue(broken.has_errors)
