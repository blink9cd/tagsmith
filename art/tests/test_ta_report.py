"""Report formatters: the exact sentences the owner reads, and well-formed JSON."""

from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_find  # noqa: E402 - import follows the src sys.path bootstrap
import ta_report  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from ta_embed import TrackArtWrite  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyPlan  # noqa: E402 - import follows the src sys.path bootstrap
from ta_proposal import OtherCandidate, Proposal, ProposalImage  # noqa: E402
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_sidecar import SidecarEntry, SidecarUndo, SidecarWrite  # noqa: E402
from ta_types import (  # noqa: E402
    AlbumArt,
    AlbumTags,
    CropKind,
    MatchKind,
    Picture,
    Sidecar,
    SourceName,
    TrackArt,
)
from ts_records import ManifestTrack, OutcomeStatus, TrackOutcome  # noqa: E402
import ts_report  # noqa: E402 - import follows the src sys.path bootstrap
from ts_undo import UndoReport, UndoStatus, UndoTrackResult  # noqa: E402

_ALBUM = Path("/album/Record")
_PNG = af.png_bytes(32, 32, text="scan")
_JPEG = af.jpeg_bytes(1000, 800, exif=True)


def _scan(
    *, cover: bytes | None = _PNG, sidecars: tuple[Sidecar, ...] = ()
) -> ta_scan.AlbumScan:
    pictures = () if cover is None else (Picture(3, "image/png", "", cover),)
    art = AlbumArt(
        _ALBUM,
        (TrackArt("01.mp3", pictures), TrackArt("02.mp3", (), "OSError: bad")),
        sidecars,
        AlbumTags("Band", "Record", 1999, 2),
    )
    return ta_scan.scan_art(art, ArtRules(min_px=16))


def _proposal(*, crop: CropKind = CropKind.NONE, below: bool = False) -> Proposal:
    return Proposal(
        SourceName.CAA,
        "Band",
        "Record (Deluxe)",
        "https://img.example/a.jpg",
        MatchKind.EDITION,
        1200,
        1180,
        below,
        "2026-12-14T00:00:00+00:00",
        "0" * 64,
        crop,
        (),
        (
            OtherCandidate(
                SourceName.APPLE, "https://img.example/b.jpg", 600, 600, MatchKind.EXACT
            ),
        ),
    )


def _find(outcome: ta_find.FindOutcome, **fields: object) -> ta_find.FindReport:
    base: dict[str, object] = {
        "album": _ALBUM,
        "outcome": outcome,
        "proposal": None,
        "notes": (),
    }
    return ta_find.FindReport(**{**base, **fields})  # type: ignore[arg-type]


def _apply(**fields: object) -> ta_apply.ArtApplyReport:
    write = TrackArtWrite("01.mp3", (), ("metadata stripped",))
    plan = ApplyPlan(_ALBUM, (write,), SidecarWrite("folder.png", b"x"), ("a note",))
    base: dict[str, object] = {
        "album": _ALBUM,
        "run_id": "r1",
        "dry_run": False,
        "plan": plan,
    }
    return ta_apply.ArtApplyReport(**{**base, **fields})  # type: ignore[arg-type]


class ScanFormatTest(unittest.TestCase):
    def test_text_lists_each_finding_with_its_detail(self) -> None:
        text = ta_report.format_scan(_scan(), json_out=False)
        for finding in _scan().findings:
            self.assertIn(finding.check.value, text)
            self.assertIn(finding.detail, text)
        self.assertIn("32 by 32", text)

    def test_text_without_a_cover_or_findings(self) -> None:
        text = ta_report.format_scan(_scan(cover=None), json_out=False)
        self.assertIn("no front cover", text)
        art = AlbumArt(_ALBUM, (), (), AlbumTags("", "", None, 0))
        clean = ta_scan.AlbumScan(art, (), None, None, None)
        self.assertIn("no findings", ta_report.format_scan(clean, json_out=False))

    def test_json_round_trips_without_image_bytes(self) -> None:
        sidecar = Sidecar("folder.png", _PNG)
        text = ta_report.format_scan(_scan(sidecars=(sidecar,)), json_out=True)
        doc = json.loads(text)
        self.assertEqual(doc["mode"], "scan")
        self.assertEqual(doc["cover"]["width"], 32)
        self.assertEqual(doc["sidecars"], ["folder.png"])
        self.assertEqual(doc["tracks"][1]["error"], "OSError: bad")
        self.assertIn("has_metadata", [f["check"] for f in doc["findings"]])
        self.assertNotIn("PNG", text)
        self.assertNotIn("Secret", text)

    def test_json_without_a_cover(self) -> None:
        doc = json.loads(ta_report.format_scan(_scan(cover=None), json_out=True))
        self.assertIsNone(doc["cover"])
        self.assertIsNone(doc["square"])


class FindFormatTest(unittest.TestCase):
    def test_proposal_line_names_source_names_size_and_path(self) -> None:
        report = _find(
            ta_find.FindOutcome.PROPOSED,
            proposal=_proposal(),
            notes=("Apple: no matching album",),
        )
        text = ta_report.format_find(report, json_out=False)
        self.assertIn("the Cover Art Archive", text)
        self.assertIn("Record (Deluxe) by Band", text)
        self.assertIn("1200 by 1180", text)
        self.assertIn(".tagsmith-art/.proposal/proposal.jpg", text)
        self.assertIn("another edition", text)
        self.assertIn("1 other candidate recorded", text)
        self.assertIn("Apple: no matching album", text)
        self.assertIn("--mode apply --cover candidate", text)

    def test_a_record_read_from_disk_names_its_recorded_images(self) -> None:
        recorded = dataclasses.replace(
            _proposal(), images=(ProposalImage("proposal.jpg", "0" * 64),), others=()
        )
        report = _find(ta_find.FindOutcome.PROPOSED, proposal=recorded)
        text = ta_report.format_find(report, json_out=False)
        self.assertIn(".tagsmith-art/.proposal/proposal.jpg", text)
        self.assertNotIn("other candidate", text)

    def test_below_minimum_sentence_is_verbatim(self) -> None:
        sentence = "the largest cover found is 600 by 600, under the 1000 minimum"
        report = _find(
            ta_find.FindOutcome.PROPOSED,
            proposal=_proposal(below=True),
            below_min=sentence,
        )
        self.assertIn(sentence, ta_report.format_find(report, json_out=False))

    def test_big_mismatch_names_both_crops(self) -> None:
        report = _find(
            ta_find.FindOutcome.PROPOSED, proposal=_proposal(crop=CropKind.CENTER)
        )
        text = ta_report.format_find(report, json_out=False)
        self.assertIn("proposal-center.jpg", text)
        self.assertIn("proposal-split.jpg", text)
        self.assertIn("--crop", text)

    def test_other_outcomes(self) -> None:
        cases = {
            ta_find.FindOutcome.NOT_NEEDED: "nothing to find",
            ta_find.FindOutcome.NOTHING_FOUND: "nothing found",
            ta_find.FindOutcome.NO_QUERY: "no search",
        }
        for outcome, words in cases.items():
            with self.subTest(outcome=outcome):
                text = ta_report.format_find(
                    _find(outcome, notes=("a note",)), json_out=False
                )
                self.assertIn(words, text)

    def test_json_round_trips(self) -> None:
        report = _find(
            ta_find.FindOutcome.PROPOSED,
            proposal=_proposal(crop=CropKind.CENTER),
            notes=("n",),
            below_min="b",
        )
        doc = json.loads(ta_report.format_find(report, json_out=True))
        self.assertEqual(doc["proposal"]["source"], "cover_art_archive")
        self.assertEqual(doc["proposal"]["others"][0]["width"], 600)
        self.assertEqual(
            doc["proposal"]["images"], ["proposal-center.jpg", "proposal-split.jpg"]
        )
        bare = json.loads(
            ta_report.format_find(_find(ta_find.FindOutcome.NOT_NEEDED), json_out=True)
        )
        self.assertIsNone(bare["proposal"])
        self.assertNotIn("Secret", json.dumps(doc))


class ApplyFormatTest(unittest.TestCase):
    def test_dry_run_says_would(self) -> None:
        text = ta_report.format_apply(_apply(dry_run=True, run_id=None), json_out=False)
        self.assertIn("would change", text)
        self.assertIn("metadata stripped", text)
        self.assertIn("would write folder.png", text)
        self.assertIn("a note", text)

    def test_a_run_lists_outcomes_and_failures(self) -> None:
        changed = TrackOutcome(status=OutcomeStatus.CHANGED)
        failed = TrackOutcome(status=OutcomeStatus.ERROR, error="boom")
        report = _apply(
            outcomes=(("01.mp3", changed), ("02.mp3", failed)),
            sidecars=(SidecarEntry("folder.png", False, None, None),),
            proposal_consumed=True,
            sidecar_error="folder.png: OSError: full",
            proposal_error="could not keep it",
            not_reached=("03.mp3",),
        )
        text = ta_report.format_apply(report, json_out=False)
        for words in (
            "changed",
            "boom",
            "wrote folder.png",
            "sidecar error: folder.png: OSError: full",
            "proposal error: could not keep it",
            "03.mp3",
            "the proposal was applied",
        ):
            self.assertIn(words, text)

    def test_a_refused_plan_and_previews(self) -> None:
        plan = ApplyPlan(
            _ALBUM, (), None, (), refusal="big mismatch", previews={"p.jpg": b"x"}
        )
        report = _apply(plan=plan, run_id=None)
        text = ta_report.format_apply(report, json_out=False)
        self.assertIn("nothing was changed", text)
        self.assertIn(".tagsmith-art/.previews", text)

    def test_a_sidecar_that_was_not_written_is_not_claimed(self) -> None:
        text = ta_report.format_apply(_apply(), json_out=False)
        self.assertNotIn("sidecar: wrote", text)

    def test_a_run_whose_record_failed_has_no_rows(self) -> None:
        text = ta_report.format_apply(_apply(record_error="r"), json_out=False)
        self.assertIn("record error: r", text)
        self.assertNotIn("nothing to change", text)

    def test_nothing_to_change(self) -> None:
        plan = ApplyPlan(_ALBUM, (), None, ())
        text = ta_report.format_apply(_apply(plan=plan, run_id=None), json_out=False)
        self.assertIn("nothing to change", text)

    def test_json_round_trips(self) -> None:
        changed = TrackOutcome(status=OutcomeStatus.CHANGED)
        report = _apply(
            outcomes=(("01.mp3", changed),),
            sidecars=(SidecarEntry("folder.png", True, "h", "b"),),
            record_error="r",
            sidecar_error="s",
            proposal_error="p",
            interrupted=True,
        )
        text = ta_report.format_apply(report, json_out=True)
        doc = json.loads(text)
        self.assertEqual(doc["tracks"][0]["status"], "changed")
        self.assertEqual(
            (doc["record_error"], doc["sidecar_error"], doc["proposal_error"]),
            ("r", "s", "p"),
        )
        self.assertEqual(doc["sidecars"], [{"name": "folder.png", "existed": True}])
        self.assertIsNone(doc["refusal"])
        dry = json.loads(
            ta_report.format_apply(_apply(dry_run=True, run_id=None), json_out=True)
        )
        self.assertEqual(dry["tracks"][0]["changes"], ["metadata stripped"])
        self.assertEqual(dry["sidecar"], "folder.png")


class UndoFormatTest(unittest.TestCase):
    def _report(self) -> ta_undo.ArtUndoReport:
        tracks = UndoReport("r1", True, (UndoTrackResult("01.mp3", UndoStatus.UNDONE),))
        return ta_undo.ArtUndoReport(
            tracks, SidecarUndo(("kept folder.jpg",), ("bad",))
        )

    def test_text_adds_the_sidecar_lines(self) -> None:
        text = ta_report.format_undo(self._report(), album=_ALBUM, json_out=False)
        self.assertIn("01.mp3", text)
        self.assertIn("sidecar: kept folder.jpg", text)
        self.assertIn("sidecar error: bad", text)

    def test_counts_line_errors_counts_sidecar_errors_too(self) -> None:
        # A failed folder.jpg restore exits 1, so its counts line must not say errors 0.
        text = ta_report.format_undo(
            self._report(),
            album=_ALBUM,
            json_out=False,
            counts_suffix=(("undo art", 0),),
        )
        self.assertIn(
            "undone 1 · unchanged 0 · already undone 0 · errors 1 · undo art 0\n", text
        )

    def test_counts_line_without_sidecar_errors_is_the_tag_halfs(self) -> None:
        tracks = UndoReport(
            "r1", True, (UndoTrackResult("01.mp3", UndoStatus.ERROR, error="x"),)
        )
        report = ta_undo.ArtUndoReport(tracks, SidecarUndo(("kept folder.jpg",), ()))
        text = ta_report.format_undo(report, album=_ALBUM, json_out=False)
        golden = ts_report.format_undo_text(
            tracks, album=_ALBUM, prog=ta_report.DEFAULT_PROG
        )
        self.assertEqual(text, golden + "sidecar: kept folder.jpg\n")
        self.assertIn("errors 1\n", text)

    def test_json_round_trips(self) -> None:
        doc = json.loads(
            ta_report.format_undo(self._report(), album=_ALBUM, json_out=True)
        )
        self.assertEqual(doc["sidecar_notes"], ["kept folder.jpg"])
        self.assertEqual(doc["sidecar_errors"], ["bad"])
        self.assertEqual(doc["tracks"][0]["status"], "undone")


def _entry(outcome: TrackOutcome) -> ManifestTrack:
    """A manifest entry carrying *outcome* as its result."""
    return ManifestTrack(path="01.mp3", before=None, after=outcome)


class AcceptFormatTest(unittest.TestCase):
    def test_names_the_art_folder_never_the_tag_half(self) -> None:
        from ts_accept import AcceptReport

        cases = (
            AcceptReport(True, True, ("r",), ()),
            AcceptReport(True, True, (), ()),
            AcceptReport(True, False, (), ()),
            AcceptReport(True, False, ("r",), (), records_dir=Path("/x/rec")),
        )
        for report in cases:
            text = ta_report.format_accept(report, album=_ALBUM, json_out=False)
            with self.subTest(report=report):
                self.assertNotIn(".tagsmith/", text)
                self.assertNotIn(".tagsmith.accepting", text)
        dry = ta_report.format_accept(cases[0], album=_ALBUM, json_out=False)
        self.assertIn("remove .tagsmith-art/", dry)
        left = ta_report.format_accept(cases[1], album=_ALBUM, json_out=False)
        self.assertIn(".tagsmith-art.accepting", left)

    def test_describes_art_changes_not_consistency(self) -> None:
        done = TrackOutcome(
            status=OutcomeStatus.CHANGED, consistency_changes=("cover replaced",)
        )
        self.assertEqual(
            ta_apply.describe_entry(_entry(done)), "changed (cover replaced)"
        )
        bare = TrackOutcome(status=OutcomeStatus.CHANGED)
        self.assertEqual(ta_apply.describe_entry(_entry(bare)), "changed")
        self.assertEqual(
            ta_apply.describe_entry(
                _entry(TrackOutcome(status=OutcomeStatus.UNCHANGED))
            ),
            "unchanged",
        )
        failed = TrackOutcome(status=OutcomeStatus.ERROR, error="boom")
        self.assertEqual(ta_apply.describe_entry(_entry(failed)), "error: boom")

    def test_discarded_lines_are_added(self) -> None:
        from ts_accept import AcceptReport

        report = AcceptReport(
            True, False, ("r",), (), discarded=(".proposal", ".previews")
        )
        text = ta_report.format_accept(report, album=_ALBUM, json_out=False)
        self.assertIn("discarded the pending proposal", text)
        self.assertIn("discarded the refused plan's previews", text)
        dry = AcceptReport(True, True, ("r",), (), discarded=(".proposal",))
        self.assertIn(
            "would discard the pending proposal",
            ta_report.format_accept(dry, album=_ALBUM, json_out=False),
        )
        doc = json.loads(ta_report.format_accept(report, album=_ALBUM, json_out=True))
        self.assertEqual(doc["discarded"], [".proposal", ".previews"])
        plain = AcceptReport(True, False, ("r",), ())
        self.assertNotIn(
            "discarded", ta_report.format_accept(plain, album=_ALBUM, json_out=False)
        )


if __name__ == "__main__":  # pragma: no cover - test suite entry point
    unittest.main()
