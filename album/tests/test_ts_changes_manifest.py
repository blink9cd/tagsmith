"""The friendly `changes` an apply records, and the manifest fields that carry them."""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_changes  # noqa: E402 - import follows src sys.path bootstrap
import ts_consistency as tc  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_run  # noqa: E402 - import follows src sys.path bootstrap

#: Every deterministic fix, a removal, a rename, and curly quotes folded to straight.
_RULES = f'{fx.FULL_FIX_RULES}\n[characters]\ncurly_quotes = "fix"\n'
_OUTCOME = tr.TrackOutcome(
    status=tr.OutcomeStatus.CHANGED,
    removed_frames=("TENC",),
    consistency_changes=("TIT2: 'a' -> 'A'",),
    changes=("Removed Encoded by", 'Title: "a" → "A"'),
)
_MANIFEST = tr.Manifest(
    run_id="20261220T120000Z",
    state=tr.RunState.COMPLETE,
    rules_digest="0" * 64,
    tracks=(tr.ManifestTrack("01.mp3", None, _OUTCOME),),
    notes=("Updated folder.jpg",),
    media=tr.MediaPair(before="sidecar/folder.jpg", after="after.jpg"),
    undo_media=tr.MediaPair(before=None, after="after-undo.png"),
)


def _document(manifest: tr.Manifest = _MANIFEST) -> dict[str, object]:
    """Return *manifest* as the JSON object its file holds."""
    loaded = json.loads(tm.manifest_bytes(manifest))
    assert isinstance(loaded, dict)
    return loaded


def _parse(document: dict[str, object]) -> tr.Manifest:
    """Parse *document* as a manifest file."""
    return tm.parse_manifest(json.dumps(document).encode("utf-8"))


def _album(root: Path) -> Path:
    """Build a one-track legacy album every kind of tag change applies to."""
    fx.write_mp3(
        root / "CD1" / "1.mp3",
        {
            "TIT2": "don\u2019t stop",
            "TPE1": "Artist",
            "TPE2": "Artist",
            "TALB": "Album",
            "TRCK": "1",
            "TYER": "2001",
            "TENC": "LAME",
        },
        tail=fx.id3v1_tail(),
        v2_version=3,
    )
    return root


def _plan(album: Path, **changes: object) -> ti.TrackPlan:
    """Plan the album's one track, adding *changes* to its consistency plan."""
    mp3 = album / "CD1" / "1.mp3"
    plan = ti.inspect_album(album, [mp3], fx.rules(_RULES)).plans[0]
    assert plan.consistency is not None
    fields: dict[str, object] = {"rename_to": "b.mp3", **changes}
    consistency = dataclasses.replace(plan.consistency, **fields)  # type: ignore[arg-type]  # a test's named overrides
    return dataclasses.replace(plan, consistency=consistency)


def _apply(album: Path, plan: ti.TrackPlan) -> tr.ManifestTrack:
    """Apply *plan* to the album's one track, as a run does."""
    entry = tr.ManifestTrack("CD1/1.mp3", fx.before_for(plan.path))
    return ta.apply_manifest_track(album, entry, plan)


class CodecTests(unittest.TestCase):
    """`changes`, `notes`, `media`, and `undo_media` in `manifest.json`."""

    def test_the_new_fields_round_trip(self) -> None:
        self.assertEqual(_parse(_document()), _MANIFEST)

    def test_unset_media_is_omitted(self) -> None:
        bare = dataclasses.replace(_MANIFEST, media=None, undo_media=None)
        document = _document(bare)
        self.assertNotIn("media", document)
        self.assertNotIn("undo_media", document)
        self.assertEqual(_parse(document), bare)

    def test_a_pair_with_no_cover_on_either_side_is_kept(self) -> None:
        """Null on both sides means no cover, which is not the same as no record."""
        empty = dataclasses.replace(_MANIFEST, media=tr.MediaPair())
        document = _document(empty)
        self.assertEqual(document["media"], {"before": None, "after": None})
        self.assertEqual(_parse(document), empty)

    def test_an_older_manifest_still_loads(self) -> None:
        """An Entry 1B file has none of the new keys."""
        document = _document()
        for key in ("notes", "media", "undo_media"):
            del document[key]
        tracks = document["tracks"]
        assert isinstance(tracks, list)
        del tracks[0]["after"]["changes"]
        older = _parse(document)
        outcome = dataclasses.replace(_OUTCOME, changes=())
        expected = dataclasses.replace(
            _MANIFEST,
            tracks=(tr.ManifestTrack("01.mp3", None, outcome),),
            notes=(),
            media=None,
            undo_media=None,
        )
        self.assertEqual(older, expected)

    def test_malformed_values_are_refused(self) -> None:
        bad: tuple[tuple[str, object], ...] = (
            ("notes", "Updated"),
            ("notes", [1]),
            ("media", "after.jpg"),
            ("media", {"before": None}),
            ("media", {"before": None, "after": "../after.jpg"}),
            ("undo_media", {"before": "/after.jpg", "after": None}),
        )
        for key, value in bad:
            with self.subTest(key=key, value=value):
                with self.assertRaises(te.ManifestSchemaError):
                    _parse({**_document(), key: value})
        document = _document()
        tracks = document["tracks"]
        assert isinstance(tracks, list)
        tracks[0]["after"]["changes"] = [None]
        with self.assertRaises(te.ManifestSchemaError):
            _parse(document)


class AppliedChangesTests(unittest.TestCase):
    """`outcome.changes` says what the apply did, in plain English."""

    def test_apply_track_records_the_tag_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = _plan(_album(Path(tmp)))
            outcome = ta.apply_track(plan.path, plan, fx.before_for(plan.path))
        self.assertEqual(outcome.changes[0], "Removed Encoded by")
        self.assertIn('Title: "don\u2019t stop" → "don\'t stop"', outcome.changes)
        # An update's recorded before is the value on disk, not the folded one.
        self.assertIn('Title: "don\u2019t stop" → "Don\'t Stop"', outcome.changes)
        self.assertIn("Year: 2001", outcome.changes)
        self.assertIn("Year: removed (old TYER frame)", outcome.changes)
        self.assertIn("ID3v2.3 → ID3v2.4", outcome.changes)
        self.assertIn("stripped the ID3v1 tail", outcome.changes)

    def test_a_rename_adds_one_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            entry = _apply(album, _plan(album))
        assert entry.after is not None
        self.assertEqual(entry.renamed_to, "CD1/b.mp3")
        self.assertEqual(entry.after.changes[-1], "Renamed to b.mp3")
        self.assertEqual(sum("b.mp3" in line for line in entry.after.changes), 1)
        self.assertIn("Removed Encoded by", entry.after.changes)

    def test_a_refused_rename_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = _album(Path(tmp))
            (album / "CD1" / "b.mp3").write_bytes(b"keep me")
            entry = _apply(album, _plan(album))
        assert entry.after is not None
        self.assertEqual(
            entry.after.changes[-1], "rename to b.mp3 refused: b.mp3 already exists"
        )

    def test_a_failed_folder_sync_stays_on_the_rename_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            consistency = tc.TrackConsistencyPlan(mp3, "a.mp3", rename_to="b.mp3")
            plan = ti.TrackPlan(mp3, (), (), consistency=consistency)
            entry = tr.ManifestTrack("a.mp3", fx.before_for(mp3))
            with mock.patch.object(
                ta.ak_files, "sync_folder", side_effect=OSError("no")
            ):
                done = ta.apply_manifest_track(Path(tmp), entry, plan)
        assert done.after is not None
        self.assertEqual(
            done.after.changes, ("Renamed to b.mp3; folder sync failed: no",)
        )

    def test_an_unchanged_track_has_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "a.mp3", {"TIT2": "X"})
            plan = ti.TrackPlan(mp3, (), ())
            outcome = ta.apply_track(mp3, plan, fx.before_for(mp3))
        self.assertEqual(outcome.changes, ())

    def test_a_dry_run_previews_the_same_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outcome = ts_run._dry_outcome(_plan(_album(Path(tmp))))
        self.assertEqual(outcome.changes[0], "Removed Encoded by")
        self.assertEqual(outcome.changes[-1], "Renamed to b.mp3")
        self.assertEqual(
            outcome.changes,
            ts_changes.format_tag_changes(
                outcome.removed_frames,
                outcome.char_changes,
                outcome.consistency_changes,
                "b.mp3",
            ),
        )


if __name__ == "__main__":
    unittest.main()
