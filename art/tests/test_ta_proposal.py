"""Tests for writing, reading, and consuming the proposal folder."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ta_layout  # noqa: E402 - import follows the src sys.path bootstrap
import ta_proposal as tp  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    CropKind,
    ImageFormat,
    MatchKind,
    ProposalError,
    SourceName,
)


def _proposal(
    crop: CropKind = CropKind.NONE, others: tuple[tp.OtherCandidate, ...] = ()
) -> tp.Proposal:
    return tp.Proposal(
        source=SourceName.APPLE,
        artist="Band",
        album="Record",
        image_url="https://img.example/a.jpg",
        kind=MatchKind.EXACT,
        width=1400,
        height=1400,
        below_min=False,
        found="2026-12-14T00:00:00+00:00",
        rules_digest="0" * 64,
        crop=crop,
        images=(),
        others=others,
    )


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


class ProposalTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name).resolve()

    def test_round_trip_records_each_image_hash(self) -> None:
        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"img"})
        self.assertEqual(folder, ta_layout.proposal_dir(self.album))
        got = tp.read_proposal(self.album)
        assert got is not None
        proposal, images = got
        self.assertEqual(images, {"proposal.jpg": b"img"})
        self.assertEqual(proposal.images[0].name, "proposal.jpg")

    def test_every_other_candidate_round_trips(self) -> None:
        others = (
            tp.OtherCandidate(
                SourceName.CAA, "https://img.example/b.jpg", 600, 600, MatchKind.EDITION
            ),
            tp.OtherCandidate(
                SourceName.DEEZER,
                "https://img.example/c.jpg",
                1000,
                1000,
                MatchKind.EXACT,
            ),
        )
        tp.write_proposal(self.album, _proposal(others=others), {"proposal.jpg": b"i"})
        got = tp.read_proposal(self.album)
        assert got is not None
        self.assertEqual(got[0].others, others)

    def test_a_new_proposal_replaces_the_old_one_whole(self) -> None:
        tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"old"})
        tp.write_proposal(
            self.album,
            _proposal(CropKind.CENTER),
            {"proposal-center.jpg": b"c", "proposal-split.jpg": b"s"},
        )
        names = sorted(p.name for p in ta_layout.proposal_dir(self.album).iterdir())
        self.assertEqual(
            names, ["proposal-center.jpg", "proposal-split.jpg", "proposal.json"]
        )
        leftovers = [
            p.name
            for p in (self.album / ".tagsmith-art").iterdir()
            if p.name != ".proposal"
        ]
        self.assertEqual(leftovers, [])

    def test_stale_build_folders_go_and_previews_stay(self) -> None:
        art = self.album / ".tagsmith-art"
        (art / ".proposal.dead.build").mkdir(parents=True)
        (art / ".proposal.dead.build" / "x").write_bytes(b"x")
        previews = ta_layout.previews_dir(self.album)
        previews.mkdir()
        (previews / "preview.jpg").write_bytes(b"p")
        link = art / ".proposal.link"
        _symlink_or_skip(self, link, self.album)
        (art / ".proposal.file").write_bytes(b"f")
        tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"i"})
        self.assertFalse((art / ".proposal.dead.build").exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue((art / ".proposal.file").exists())
        self.assertEqual((previews / "preview.jpg").read_bytes(), b"p")

    def test_an_edited_image_is_refused(self) -> None:
        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"img"})
        (folder / "proposal.jpg").write_bytes(b"edited")
        with self.assertRaises(ProposalError):
            tp.read_proposal(self.album)

    def test_a_malformed_record_is_refused(self) -> None:
        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"img"})
        record = folder / tp.PROPOSAL_RECORD
        for text in (json.dumps({"source": "apple"}), "[1]", "not json"):
            record.write_text(text, encoding="utf-8", newline="\n")
            with self.assertRaises(ProposalError):
                tp.read_proposal(self.album)

    def test_none_when_absent_and_consume_moves_it_into_the_run(self) -> None:
        self.assertIsNone(tp.read_proposal(self.album))
        self.assertFalse(tp.consume_proposal(self.album, self.album / "run"))
        tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"img"})
        run_dir = self.album / ".tagsmith-art" / "run"
        run_dir.mkdir()
        self.assertTrue(tp.consume_proposal(self.album, run_dir))
        self.assertTrue((run_dir / "proposal" / "proposal.jpg").is_file())
        self.assertIsNone(tp.read_proposal(self.album))

    def test_the_owners_own_image_has_no_source(self) -> None:
        own = _proposal()
        own = tp.dataclasses.replace(own, source=None)
        tp.write_proposal(self.album, own, {"proposal.jpg": b"i"})
        got = tp.read_proposal(self.album)
        assert got is not None
        self.assertIsNone(got[0].source)

    def _hand_edit(self, folder: Path, name: str) -> None:
        record = folder / tp.PROPOSAL_RECORD
        doc = json.loads(record.read_text(encoding="utf-8"))
        doc["images"][0]["name"] = name
        record.write_text(json.dumps(doc), encoding="utf-8", newline="\n")

    def test_a_recorded_name_outside_the_known_set_is_refused(self) -> None:
        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"i"})
        (self.album / ".tagsmith-art" / "x").write_bytes(b"i")
        self._hand_edit(folder, "../x")
        with self.assertRaises(ProposalError):
            tp.read_proposal(self.album)

    def test_a_missing_image_file_is_a_proposal_error(self) -> None:
        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"i"})
        (folder / "proposal.jpg").unlink()
        with self.assertRaises(ProposalError):
            tp.read_proposal(self.album)

    def test_empty_images_list_is_rejected_by_parse_and_pick(self) -> None:
        import ta_plan

        folder = tp.write_proposal(self.album, _proposal(), {"proposal.jpg": b"i"})
        record = folder / tp.PROPOSAL_RECORD
        doc = json.loads(record.read_text(encoding="utf-8"))
        doc["images"] = []
        record.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
        with self.assertRaises(ProposalError):
            tp.read_proposal(self.album)
        with self.assertRaises(ta_plan.ArtError):
            ta_plan._pick_proposal(
                (tp.dataclasses.replace(_proposal(), images=()), {}), None
            )

    def test_symlinked_proposal_dir_is_refused(self) -> None:
        folder = ta_layout.proposal_dir(self.album)
        folder.parent.mkdir(parents=True, exist_ok=True)
        _symlink_or_skip(self, folder, self.album / "missing", target_is_directory=True)
        with self.assertRaises(ProposalError):
            tp.read_proposal(self.album)

    def test_a_non_https_url_is_refused_at_write(self) -> None:
        bad = tp.dataclasses.replace(_proposal(), image_url="http://img.example/a")
        with self.assertRaises(ProposalError):
            tp.write_proposal(self.album, bad, {"proposal.jpg": b"i"})
        other = tp.OtherCandidate(
            SourceName.CAA, "file:///etc/passwd", 1, 1, MatchKind.EXACT
        )
        with self.assertRaises(ProposalError):
            tp.write_proposal(
                self.album, _proposal(others=(other,)), {"proposal.jpg": b"i"}
            )
        self.assertFalse(ta_layout.proposal_dir(self.album).exists())

    def test_image_names(self) -> None:
        self.assertEqual(tp.image_name(CropKind.NONE), "proposal.jpg")
        self.assertEqual(tp.image_name(CropKind.MIDPOINT), "proposal.jpg")
        self.assertEqual(tp.image_name(CropKind.SPLIT), "proposal-split.jpg")
        self.assertEqual(
            tp.image_name(CropKind.CENTER, ImageFormat.PNG), "proposal-center.png"
        )


if __name__ == "__main__":
    unittest.main()
