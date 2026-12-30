"""Tests for `ts_consistency` (album planning, rename pre-flight) and `inspect_album`."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_album_checks as tac  # noqa: E402 - import follows src sys.path bootstrap
import ts_consistency as tc  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
from ts_consistency_rules import (  # noqa: E402 - import follows src sys.path bootstrap
    CheckAction,
    ConsistencyCheck,
)

#: Rules folding accents before the consistency checks run.
_FOLD_RULES = """
schema = 1

[characters]
preset = "keys_only"
accents = "fix"

[consistency]
"""


def _band_album(root: Path) -> Path:
    """Build a two-track album that trips every deterministic check."""
    album = root / "The Band" / "Great Album (2001)"
    fx.write_mp3(
        album / "1.mp3",
        {
            "TIT2": "song one (feat. Guest)",
            "TPE1": "The Band",
            "TPE2": "The Band",
            "TALB": "Great Album",
            "TRCK": "1",
            "TCON": "Rock",
            "TSOT": "song one",
        },
        tail=fx.ape_tail([("MP3GAIN_MINMAX", b"000,210"), ("Comment", b"x")])
        + fx.id3v1_tail(),
        v2_version=3,
    )
    fx.write_mp3(
        album / "2.mp3",
        {
            "TIT2": "Second Song",
            "TPE1": "The Band feat. X",
            "TPE2": "The Band",
            "TALB": "Great  Album",
            "TRCK": "2",
            "TCON": "Pop",
            "TCMP": "0",
        },
    )
    return album


def _plan(album: Path, rules_text: str) -> tc.AlbumConsistencyPlan:
    """Inspect every MP3 under *album* and plan its consistency pass."""
    rules = fx.rules(rules_text)
    # Match lowercase ".mp3" only so a case-insensitive host does not sweep up a
    # non-MP3 ".MP3" collision fixture.
    tracks = [p for p in sorted(album.rglob("*.mp3")) if p.suffix == ".mp3"]
    plans = [ti.inspect_track(path, rules) for path in tracks]
    return tc.plan_album_consistency(album, plans, rules)


def _updates(track: tc.TrackConsistencyPlan) -> dict[str, str | None]:
    """Map each planned frame update to its value (None: remove the frame)."""
    return {u.frame_key: None if u.remove else u.after for u in track.updates}


class FullFixPlanTests(unittest.TestCase):
    """A configured `[consistency]` with renames plans every deterministic fix."""

    def setUp(self) -> None:
        """Build the album and plan it under the full fix rules."""
        self._tmp = tempfile.TemporaryDirectory()
        self.album = _band_album(Path(self._tmp.name))
        self.plan = _plan(self.album, fx.FULL_FIX_RULES)
        self.one, self.two = self.plan.tracks

    def tearDown(self) -> None:
        """Remove the temporary album."""
        self._tmp.cleanup()

    def test_text_checks_feed_the_frame_updates(self) -> None:
        """Featuring, case and sort fixes land as their last fix value."""
        self.assertEqual(self.one.rel_path, "1.mp3")
        updates = _updates(self.one)
        self.assertEqual(updates["TIT2"], "Song One")
        self.assertEqual(updates["TSOT"], "Song One")
        self.assertEqual(updates["TRCK"], "01/02")
        checks = {f.check for f in self.one.text_findings}
        self.assertIn(ConsistencyCheck.FEATURING, checks)
        self.assertIn(ConsistencyCheck.CAPITALIZATION, checks)

    def test_album_checks_use_text_fixed_values(self) -> None:
        """Whitespace, artist alignment and TCMP removal are planned for track 2."""
        updates = _updates(self.two)
        self.assertEqual(updates["TALB"], "Great Album")
        self.assertEqual(updates["TPE1"], "The Band")
        self.assertIsNone(updates["TCMP"])
        self.assertEqual(updates["TRCK"], "02/02")
        described = [u.describe() for u in self.two.updates]
        self.assertIn("TCMP: removed (was '0')", described)
        self.assertIn("TPE1: 'The Band feat. X' -> 'The Band'", described)

    def test_renames_use_final_tags(self) -> None:
        """R14: planned names carry the stripped title and the aligned artist."""
        self.assertEqual(self.one.rename_to, "01 - The Band - Song One.mp3")
        self.assertEqual(self.two.rename_to, "02 - The Band - Second Song.mp3")
        self.assertEqual(
            self.plan.renames,
            (
                ("1.mp3", "01 - The Band - Song One.mp3"),
                ("2.mp3", "02 - The Band - Second Song.mp3"),
            ),
        )

    def test_tag_version_plan_is_written_only_where_needed(self) -> None:
        """The ID3v2.3 track with legacy tails upgrades; the v2.4 track does not."""
        self.assertTrue(self.one.write_tag_version)
        self.assertTrue(self.one.tag_version.strip_id3v1)
        self.assertTrue(self.one.tag_version.filter_ape)
        self.assertFalse(self.two.write_tag_version)
        self.assertTrue(self.one.needs_write)
        self.assertTrue(self.plan.needs_write)

    def test_album_level_findings_become_notices(self) -> None:
        """Disagreements and folder names are notices, never writes."""
        joined = "\n".join(self.plan.notices)
        self.assertIn(
            "one_album_one_value: tracks disagree on TCON: Pop | Rock", joined
        )
        self.assertIn("filenames: album folder", joined)
        self.assertTrue(any(f.rel_path is None for f in self.plan.findings))

    def test_folder_notice_names_folder_and_expected_once(self) -> None:
        """The folder mismatch line quotes both names and does not repeat the folder."""
        self.assertIn(
            'filenames: album folder "Great Album (2001)" differs from TALB;'
            ' expected "Great Album"',
            self.plan.notices,
        )
        self.assertFalse(
            any(n.endswith(": Great Album (2001)") for n in self.plan.notices),
            self.plan.notices,
        )


class NoticeLineTests(unittest.TestCase):
    """Only a finding flagged as naming its value drops the `: <before>` suffix."""

    def _finding(self, *, names_before: bool) -> tac.AlbumFinding:
        return tac.AlbumFinding(
            ConsistencyCheck.ONE_ALBUM_ONE_VALUE,
            None,
            "TALB",
            "A",
            None,
            CheckAction.REPORT,
            'tracks disagree with "A"',
            names_before,
        )

    def test_quoted_value_without_flag_keeps_its_suffix(self) -> None:
        line = tc._notice(self._finding(names_before=False))
        self.assertEqual(line, 'one_album_one_value: tracks disagree with "A": A')

    def test_flagged_finding_drops_its_suffix(self) -> None:
        line = tc._notice(self._finding(names_before=True))
        self.assertEqual(line, 'one_album_one_value: tracks disagree with "A"')


class ReportOnlyPlanTests(unittest.TestCase):
    """Entry 1A rules (no `[consistency]`) report every Entry 1B check."""

    def test_entry_1a_rules_plan_no_writes(self) -> None:
        """Every finding reports; nothing is written or renamed."""
        with tempfile.TemporaryDirectory() as tmp:
            plan = _plan(_band_album(Path(tmp)), fx.ENTRY_1A_RULES)
        self.assertFalse(plan.needs_write)
        self.assertEqual(plan.renames, ())
        for track in plan.tracks:
            self.assertEqual(track.updates, ())
            self.assertFalse(track.write_tag_version)
            self.assertIsNone(track.rename_to)
            self.assertTrue(track.tag_version.needs_work or track.album_findings)
        actions = {f.action for f in plan.findings}
        self.assertEqual(actions, {CheckAction.REPORT})

    def test_filenames_report_never_plans_a_rename(self) -> None:
        """`rename_tracks = false` keeps a mismatched name as a report."""
        with tempfile.TemporaryDirectory() as tmp:
            plan = _plan(_band_album(Path(tmp)), fx.FIX_NO_RENAME_RULES)
        self.assertEqual(plan.renames, ())
        names = [
            f
            for f in plan.findings
            if f.check is ConsistencyCheck.FILENAMES and f.rel_path
        ]
        self.assertTrue(names)
        self.assertTrue(all(f.action is CheckAction.REPORT for f in names))
        self.assertTrue(plan.needs_write)


class MultiDiscPlanTests(unittest.TestCase):
    """Disc subfolders: `TPOS` totals, unplaced tracks and gaps."""

    def test_disc_numbers_and_unplaced_track(self) -> None:
        """Placed tracks get `D/N`; an unplaced one is only reported (R15)."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Artist" / "Album"
            common = {"TPE1": "Artist", "TPE2": "Artist", "TALB": "Album"}
            fx.write_mp3(
                album / "Disc 1" / "01 - Artist - A.mp3",
                {**common, "TIT2": "A", "TRCK": "1", "TPOS": "1"},
            )
            fx.write_mp3(
                album / "Disc 2" / "03 - Artist - B.mp3",
                {**common, "TIT2": "B", "TRCK": "3", "TPOS": "2"},
            )
            fx.write_mp3(
                album / "Disc 2" / "x.mp3", {**common, "TIT2": "C", "TRCK": "1"}
            )
            plan = _plan(album, fx.FULL_FIX_RULES)
        by_rel = {t.rel_path: t for t in plan.tracks}
        self.assertEqual(_updates(by_rel["Disc 1/01 - Artist - A.mp3"])["TPOS"], "1/2")
        self.assertEqual(_updates(by_rel["Disc 2/03 - Artist - B.mp3"])["TPOS"], "2/2")
        unplaced = by_rel["Disc 2/x.mp3"]
        self.assertNotIn("TPOS", _updates(unplaced))
        self.assertIsNone(unplaced.rename_to)
        self.assertTrue(any(f.after is None for f in unplaced.album_findings))
        self.assertTrue(any("missing track numbers 1, 2" in n for n in plan.notices))


class CollisionPreflightTests(unittest.TestCase):
    """R4: the pure collision helper and its use while planning."""

    def test_duplicate_targets_are_both_refused(self) -> None:
        """Two tracks aiming at one name (ignoring case) both stay put."""
        kept, notices = tc.drop_colliding_renames(
            {"a.mp3": "01 - X - Y.mp3", "b.mp3": "01 - x - y.mp3"},
            existing=("a.mp3", "b.mp3"),
        )
        self.assertEqual(kept, {})
        self.assertEqual(len(notices), 2)
        self.assertIn("a.mp3", notices[0])

    def test_collisions_compare_nfc_forms(self) -> None:
        """R26: names equal after NFC collide, and a track's own NFD name is its own."""
        nfc, nfd = "Caf\u00e9.mp3", "Cafe\u0301.mp3"
        kept, notices = tc.drop_colliding_renames(
            {"a.mp3": nfc, "b.mp3": nfd}, existing=("a.mp3", "b.mp3")
        )
        self.assertEqual((kept, len(notices)), ({}, 2))
        kept, notices = tc.drop_colliding_renames(
            {"a.mp3": nfc}, existing=("a.mp3", nfd)
        )
        self.assertEqual((kept, len(notices)), ({}, 1))
        kept, notices = tc.drop_colliding_renames({nfd: nfc}, existing=(nfd,))
        self.assertEqual((kept, notices), ({nfd: nfc}, ()))

    def test_existing_file_blocks_but_own_name_does_not(self) -> None:
        """An untouched file blocks a target; a case-only self rename is fine."""
        kept, notices = tc.drop_colliding_renames(
            {
                "Disc 1/a.mp3": "taken.mp3",
                "Disc 1/b.mp3": "B.mp3",
                "Disc 2/a.mp3": "taken.mp3",
            },
            existing=(
                "Disc 1/a.mp3",
                "Disc 1/b.mp3",
                "Disc 1/TAKEN.mp3",
                "Disc 2/a.mp3",
            ),
        )
        self.assertEqual(kept, {"Disc 1/b.mp3": "B.mp3", "Disc 2/a.mp3": "taken.mp3"})
        self.assertEqual(
            notices,
            (
                "filenames: rename refused for Disc 1/a.mp3: Disc 1/taken.mp3 "
                "collides with an existing file",
            ),
        )

    def test_planning_demotes_a_colliding_rename(self) -> None:
        """A blocked rename is dropped, reported, and leaves a notice."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _band_album(Path(tmp))
            (album / "01 - The Band - Song One.MP3").write_bytes(b"other")
            plan = _plan(album, fx.FULL_FIX_RULES)
        one = plan.tracks[0]
        self.assertIsNone(one.rename_to)
        names = [f for f in one.album_findings if f.check is ConsistencyCheck.FILENAMES]
        self.assertEqual({f.action for f in names}, {CheckAction.REPORT})
        self.assertTrue(any("rename refused for 1.mp3" in n for n in plan.notices))
        self.assertEqual(plan.renames, (("2.mp3", "02 - The Band - Second Song.mp3"),))


class TrackReadingTests(unittest.TestCase):
    """How tags are read into the checks: folds, removals, odd frames, no tag."""

    def test_folds_and_removals_feed_the_checks(self) -> None:
        """An accent fold precedes whitespace; a multi-valued frame is never checked."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Album"
            fx.write_mp3(
                album / "01 - A - Cafe Song.mp3",
                {
                    "TIT2": "Café  Song",
                    "TPE1": ["A", "B"],
                    "TALB": "Album",
                    "TRCK": "01/01",
                },
            )
            plan = _plan(album, _FOLD_RULES)
        (track,) = plan.tracks
        updates = _updates(track)
        self.assertEqual(updates, {"TIT2": "Cafe Song"})
        self.assertEqual(track.updates[0].before, "Café  Song")
        keys = {f.frame_key for f in track.text_findings}
        self.assertNotIn("TPE1", keys)

    def test_tagless_track_plans_only_its_tail(self) -> None:
        """No ID3v2 tag: an ID3v1 tail is still stripped, nothing else planned."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Album"
            fx.write_mp3(album / "raw.mp3", tail=fx.id3v1_tail())
            plan = _plan(album, fx.FULL_FIX_RULES)
        (track,) = plan.tracks
        self.assertTrue(track.write_tag_version)
        self.assertEqual(track.updates, ())
        self.assertIsNone(track.rename_to)

    def test_report_tag_versions_never_writes(self) -> None:
        """`tag_versions = "report"` keeps the plan but writes nothing."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Album"
            fx.write_mp3(album / "raw.mp3", tail=fx.id3v1_tail())
            plan = _plan(album, "schema = 1\n[consistency]\ntag_versions = 'report'\n")
        (track,) = plan.tracks
        self.assertTrue(track.tag_version.needs_work)
        self.assertFalse(track.write_tag_version)
        self.assertFalse(plan.needs_write)

    def test_unparseable_ape_tail_is_reported_not_raised(self) -> None:
        """I1: an APEv2 tail the strict parser rejects becomes a finding per track."""
        tail = fx.ape_tail([("K", b"v")]) + fx.id3v1_tail()
        for rules_text, writes in (
            (fx.ENTRY_1A_RULES, False),
            (fx.FULL_FIX_RULES, True),
        ):
            with self.subTest(writes=writes), tempfile.TemporaryDirectory() as tmp:
                album = Path(tmp) / "Album"
                fx.write_mp3(album / "a.mp3", {"TIT2": "A"}, tail=tail)
                fx.write_mp3(album / "b.mp3", {"TIT2": "B"})
                plan = _plan(album, rules_text)
                version = plan.tracks[0].tag_version
                self.assertIn("APEv2 tail unparseable: left as is", version.findings)
                self.assertFalse(version.filter_ape)
                self.assertTrue(version.strip_id3v1)
                self.assertEqual(plan.tracks[0].write_tag_version, writes)

    def test_unreadable_tag_raises(self) -> None:
        """A corrupt ID3v2 tag is a `TagSliceError`, as in `inspect_track`."""
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Album"
            album.mkdir()
            bad = album / "bad.mp3"
            bad.write_bytes(b"ID3\x05\x00\x00\x00\x00\x00\x00" + fx.AUDIO_FRAME)
            plan = ti.TrackPlan(path=bad, field_findings=(), text_checks=())
            with self.assertRaises(te.TagSliceError):
                tc.plan_album_consistency(album, [plan], fx.rules(fx.FULL_FIX_RULES))

    def test_album_at_filesystem_root_has_no_artist_folder(self) -> None:
        """The artist folder name is None when the album has no parent name."""
        self.assertIsNone(tc.artist_folder_name(Path("/")))
        self.assertEqual(tc.artist_folder_name(Path("/a/b")), "a")


class InspectAlbumTests(unittest.TestCase):
    """`ts_inspect.inspect_album` embeds each track's consistency plan."""

    def test_consistency_alone_marks_a_track_dirty(self) -> None:
        """A track with only Entry 1B work needs a change; a clean one does not."""
        with tempfile.TemporaryDirectory() as tmp:
            album = _band_album(Path(tmp))
            clean = fx.write_mp3(album / "clean" / "c.mp3")
            rules = fx.rules(fx.FULL_FIX_RULES)
            tracks = sorted(album.glob("*.mp3"))
            result = ti.inspect_album(album, tracks, rules)
            single = ti.inspect_album(clean.parent, [clean], rules)
        self.assertEqual([p.path for p in result.plans], tracks)
        two = result.plans[1]
        self.assertEqual(two.removed_keys, ())
        self.assertIsNotNone(two.consistency)
        self.assertTrue(two.needs_change)
        self.assertTrue(result.needs_change)
        self.assertIs(result.plans[0].consistency, result.consistency.tracks[0])
        self.assertFalse(single.needs_change)
        self.assertFalse(ti.TrackPlan(clean, (), ()).needs_change)


if __name__ == "__main__":
    unittest.main()
