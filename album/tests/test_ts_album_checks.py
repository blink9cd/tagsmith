"""Unit and Hypothesis property tests for `ts_album_checks`.

Covers the seven album-wide checks (`artist_album_artist`, `track_numbers`,
`disc_numbers`, `numbering`, `one_album_one_value`, `compilation`, `filenames`), the
`ignore` suppressing a check, multi-disc tracks with no usable `TPOS`, fuzzing of the
album checker, and a property that applying every tag fix converges. The name helpers
and the `filenames` results are tested in `test_ts_album_names`.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_album_checks",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_album_checks")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_album_checks as ac  # noqa: E402 - import follows ts_located bootstrap
import ts_chars as tc  # noqa: E402 - import follows ts_located bootstrap
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
from ts_char_types import (  # noqa: E402 - import follows ts_located bootstrap
    CharPreset,
    CharRules,
)

Check = cr.ConsistencyCheck
Action = cr.CheckAction

#: Folds every untypable kind, so filenames come out plain ASCII.
_KEYS_ONLY = tc.rules_for_preset(CharPreset.KEYS_ONLY)
#: Characters a filename must never carry.
_UNSAFE = frozenset('/\\:*?"<>|')


def _rules(
    overrides: dict[cr.ConsistencyCheck, cr.CheckAction] | None = None,
    *,
    rename_tracks: bool = False,
) -> cr.ConsistencyRules:
    """Return configured-default consistency rules with *overrides* applied."""
    actions = dict(cr.configured_consistency_defaults())
    actions.update(overrides or {})
    return cr.ConsistencyRules(actions=actions, rename_tracks=rename_tracks)


#: Album-level fields every clean test track shares; `_track` fills the rest.
_BASE = ac.TrackTagSnapshot(
    "", "", "", "Band", "Band", "Record", "", "", "2001", "Rock", ""
)


def _track(num: int, total: int = 3, **fields: str) -> ac.TrackTagSnapshot:
    """Return a clean snapshot of track *num* of a single-artist album."""
    title = fields.pop("title", f"Song {num}")
    artist = fields.pop("artist", "Band")
    name = f"{num:02d} - {artist} - {title}.mp3"
    fields.setdefault("track_raw", f"{num:02d}/{total:02d}")
    clean = replace(_BASE, rel_path=name, filename=name, title=title, artist=artist)
    return replace(clean, **fields)


def _album(total: int = 3) -> list[ac.TrackTagSnapshot]:
    """Return a clean album of *total* tracks."""
    return [_track(n, total) for n in range(1, total + 1)]


def _run(
    tracks: list[ac.TrackTagSnapshot],
    rules: cr.ConsistencyRules | None = None,
    *,
    album_dir: str = "Record",
    artist_dir: str | None = "Band",
    char_rules: CharRules = _KEYS_ONLY,
) -> tuple[ac.AlbumFinding, ...]:
    """Run the album checker with defaults for the arguments a test does not vary."""
    return ac.check_album_consistency(
        album_dir, artist_dir, tracks, rules or _rules(), char_rules
    )


def _of(
    findings: tuple[ac.AlbumFinding, ...], check: cr.ConsistencyCheck
) -> list[ac.AlbumFinding]:
    """Return the findings of one *check*."""
    return [f for f in findings if f.check is check]


def _pairs(found: list[ac.AlbumFinding]) -> list[tuple[str, str | None]]:
    """Return each finding's (before, after)."""
    return [(f.before, f.after) for f in found]


class CleanAlbumTest(unittest.TestCase):
    """A clean album yields no findings, and `ignore` silences every check."""

    def test_clean_and_empty_albums_have_no_findings(self) -> None:
        self.assertEqual((_run(_album()), _run([])), ((), ()))

    def test_ignore_suppresses_every_check(self) -> None:
        messy = [
            _track(1, artist="Other", track_raw="1", compilation="0", genre="Pop"),
            _track(1, filename="x.mp3", album="Other", year="1999"),
        ]
        rules = _rules(dict.fromkeys(Check, Action.IGNORE))
        self.assertEqual(_run(messy, rules, album_dir="Wrong", artist_dir="Bänd"), ())


class ArtistAlbumArtistTest(unittest.TestCase):
    """`artist_album_artist` aligns TPE1 to a unanimous non-compilation TPE2."""

    def test_normal_album_fixes_track_artist(self) -> None:
        tracks = _album()
        tracks[1] = replace(tracks[1], artist="Band feat. Guest")
        found = _of(_run(tracks), Check.ARTIST_ALBUM_ARTIST)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].rel_path, tracks[1].rel_path)
        self.assertEqual(found[0].frame_key, "TPE1")
        self.assertEqual(found[0].before, "Band feat. Guest")
        self.assertEqual(found[0].after, "Band")
        self.assertIs(found[0].action, Action.FIX)

    def test_report_action_still_carries_target(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], artist="Bnad")
        rules = _rules({Check.ARTIST_ALBUM_ARTIST: Action.REPORT})
        found = _of(_run(tracks, rules), Check.ARTIST_ALBUM_ARTIST)
        self.assertEqual(
            [(f.after, f.action) for f in found], [("Band", Action.REPORT)]
        )

    def test_tcmp_compilation_leaves_track_artists(self) -> None:
        tracks = [replace(t, compilation="1") for t in _album()]
        tracks[0] = replace(tracks[0], artist="Someone")
        self.assertEqual(_of(_run(tracks), Check.ARTIST_ALBUM_ARTIST), [])

    def test_various_artists_leaves_track_artists(self) -> None:
        tracks = [
            replace(t, album_artist="Various Artists", artist=f"A{i}", compilation="1")
            for i, t in enumerate(_album())
        ]
        self.assertEqual(_of(_run(tracks), Check.ARTIST_ALBUM_ARTIST), [])

    def test_split_album_artist_is_not_aligned(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], album_artist="Other", artist="Other")
        self.assertEqual(_of(_run(tracks), Check.ARTIST_ALBUM_ARTIST), [])

    def test_empty_album_artist_is_not_aligned(self) -> None:
        tracks = [
            replace(t, album_artist="", artist=f"A{i}") for i, t in enumerate(_album())
        ]
        self.assertEqual(_of(_run(tracks), Check.ARTIST_ALBUM_ARTIST), [])


class TrackNumbersTest(unittest.TestCase):
    """`track_numbers` zero-pads TRCK to `NN/TT` per disc."""

    def test_pads_number_and_total(self) -> None:
        tracks = [replace(t, track_raw=f"{t.track_raw[1]}/9") for t in _album(9)]
        found = _of(_run(tracks), Check.TRACK_NUMBERS)
        self.assertEqual(found[0].before, "1/9")
        self.assertEqual(found[0].after, "01/09")
        self.assertEqual(found[0].frame_key, "TRCK")
        self.assertIs(found[0].action, Action.FIX)
        self.assertEqual(len(found), 9)

    def test_adds_missing_total_from_disc_count(self) -> None:
        tracks = _album(12)
        tracks[0] = replace(tracks[0], track_raw="1")
        found = _of(_run(tracks), Check.TRACK_NUMBERS)
        self.assertEqual(_pairs(found), [("1", "01/12")])

    def test_hundred_track_disc_uses_width_three(self) -> None:
        tracks = [replace(t, track_raw=str(i + 1)) for i, t in enumerate(_album(100))]
        found = _of(_run(tracks), Check.TRACK_NUMBERS)
        self.assertEqual(found[0].after, "001/100")
        self.assertEqual(found[-1].after, "100/100")

    def test_unparseable_number_is_left_to_numbering(self) -> None:
        tracks = _album()
        tracks[2] = replace(tracks[2], track_raw="three")
        self.assertEqual(_of(_run(tracks), Check.TRACK_NUMBERS), [])

    def test_each_disc_has_its_own_total(self) -> None:
        tracks = [
            _track(1, 2, disc_raw="1/2"),
            _track(2, 2, disc_raw="1/2"),
            _track(1, 1, disc_raw="2/2", rel_path="Disc 2/a.mp3"),
        ]
        self.assertEqual(_of(_run(tracks), Check.TRACK_NUMBERS), [])


class DiscNumbersTest(unittest.TestCase):
    """`disc_numbers` writes `D/N` on multi-disc albums only."""

    def test_multi_disc_formats_tpos(self) -> None:
        tracks = [_track(1, 1, disc_raw="1"), _track(1, 1, disc_raw="2")]
        found = _of(_run(tracks), Check.DISC_NUMBERS)
        self.assertEqual(_pairs(found), [("1", "1/2"), ("2", "2/2")])
        self.assertEqual(found[0].frame_key, "TPOS")
        self.assertIs(found[0].action, Action.FIX)

    def test_single_disc_is_left_as_set(self) -> None:
        tracks = [replace(t, disc_raw="1/1") for t in _album()]
        tracks[0] = replace(tracks[0], disc_raw="1")
        self.assertEqual(_of(_run(tracks), Check.DISC_NUMBERS), [])

    def test_single_disc_album_missing_tpos_is_disc_one(self) -> None:
        tracks = [_track(1, 2, disc_raw="1/1"), _track(2, 2, disc_raw="?")]
        self.assertEqual(_run(tracks), ())

    def test_unplaced_track_is_reported_and_kept_out_of_discs(self) -> None:
        loose = _track(1, 9, disc_raw="", rel_path="loose.mp3")
        tracks = [_track(1, 1, disc_raw="1/2"), _track(1, 1, disc_raw="2/2"), loose]
        found = _run(tracks)
        self.assertEqual(
            [(f.check, f.rel_path, f.after, f.action) for f in found],
            [(Check.DISC_NUMBERS, "loose.mp3", None, Action.REPORT)],
        )

    def test_lone_disc_above_one_is_left_as_set(self) -> None:
        tracks = [replace(t, disc_raw="2/3") for t in _album()]
        self.assertEqual(_run(tracks), ())

    def test_tpos_total_marks_album_multi_disc(self) -> None:
        loose = [_track(n, 4, disc_raw="", rel_path=f"loose{n}") for n in (1, 2)]
        tracks = [_track(1, 2, disc_raw="1/2"), _track(2, 2, disc_raw="1/2"), *loose]
        found = _run(tracks)
        self.assertEqual(
            [(f.check, f.rel_path, f.after) for f in found],
            [
                (Check.DISC_NUMBERS, "loose1", None),
                (Check.DISC_NUMBERS, "loose2", None),
            ],
        )

    def test_missing_tpos_beside_disc_two_is_unplaced(self) -> None:
        tracks = [_track(1, 1, disc_raw="x"), _track(1, 1, disc_raw="2/2")]
        found = _of(_run(tracks), Check.DISC_NUMBERS)
        self.assertEqual(_pairs(found), [("x", None)])

    def test_disc_gap_uses_highest_disc(self) -> None:
        tracks = [_track(1, 1, disc_raw="1/3"), _track(1, 1, disc_raw="3/3")]
        self.assertEqual(_of(_run(tracks), Check.DISC_NUMBERS), [])


class NumberingTest(unittest.TestCase):
    """`numbering` reports gaps, duplicates, bad TRCK and filename mismatches only."""

    def _numbering(self, tracks: list[ac.TrackTagSnapshot]) -> list[ac.AlbumFinding]:
        found = _of(_run(tracks), Check.NUMBERING)
        for finding in found:
            self.assertIsNone(finding.after)
            self.assertIs(finding.action, Action.REPORT)
        return found

    def test_gap_is_reported(self) -> None:
        tracks = [_track(1, 3), _track(3, 3)]
        found = self._numbering(tracks)
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0].rel_path)
        self.assertIn("2", found[0].message)

    def test_long_gap_is_counted_not_listed(self) -> None:
        found = self._numbering([_track(1, 50), _track(50, 50)])
        self.assertEqual(len(found), 1)
        self.assertIn("48 track numbers missing below 50", found[0].message)

    def test_duplicate_is_reported(self) -> None:
        tracks = [
            _track(1, 2),
            _track(2, 2),
            _track(2, 2, rel_path="dup.mp3", filename="02 - Band - Song 2.mp3"),
        ]
        found = self._numbering(tracks)
        self.assertEqual(
            sorted(f.rel_path or "" for f in found),
            ["02 - Band - Song 2.mp3", "dup.mp3"],
        )
        self.assertTrue(all("duplicate" in f.message for f in found))

    def test_unparseable_trck_is_reported(self) -> None:
        tracks = _album()
        tracks[1] = replace(tracks[1], track_raw="")
        tracks[2] = replace(tracks[2], track_raw="0/3")
        found = self._numbering(tracks)
        self.assertEqual(
            {f.rel_path for f in found}, {tracks[1].rel_path, tracks[2].rel_path}
        )
        self.assertEqual({f.frame_key for f in found}, {"TRCK"})

    def test_filename_number_mismatch_is_reported(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], filename="07 - Band - Song 1.mp3")
        found = self._numbering(tracks)
        self.assertEqual(len(found), 1)
        self.assertIn("07", found[0].message)

    def test_overlong_filename_number_is_not_compared(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], filename="1234567 - Band - Song 1.mp3")
        tracks[1] = replace(tracks[1], filename="123456 - Band - Song 2.mp3")
        found = self._numbering(tracks)
        self.assertEqual([f.rel_path for f in found], [tracks[1].rel_path])

    def test_filename_without_number_is_not_a_mismatch(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], filename="Band - Song 1.mp3")
        self.assertEqual(self._numbering(tracks), [])

    def test_ignore_silences_numbering(self) -> None:
        tracks = [_track(1, 3), _track(3, 3)]
        rules = _rules({Check.NUMBERING: Action.IGNORE})
        self.assertEqual(_of(_run(tracks, rules), Check.NUMBERING), [])


class OneAlbumOneValueTest(unittest.TestCase):
    """`one_album_one_value` reports cross-track disagreements without guessing."""

    def test_each_disagreeing_field_is_reported_once(self) -> None:
        tracks = _album()
        tracks[0] = replace(
            tracks[0], album="Record (Deluxe)", year="2002-05-01", genre="Pop"
        )
        tracks[1] = replace(tracks[1], album_artist="The Band", artist="The Band")
        found = _of(_run(tracks), Check.ONE_ALBUM_ONE_VALUE)
        self.assertEqual(
            sorted(f.frame_key or "" for f in found), ["TALB", "TCON", "TDRC", "TPE2"]
        )
        for finding in found:
            self.assertIsNone(finding.after)
            self.assertIsNone(finding.rel_path)
            self.assertIs(finding.action, Action.REPORT)
        talb = next(f for f in found if f.frame_key == "TALB")
        self.assertIn("Record (Deluxe)", talb.before)

    def test_year_compares_only_the_four_digit_year(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], year="2001-06-01")
        self.assertEqual(_of(_run(tracks), Check.ONE_ALBUM_ONE_VALUE), [])

    def test_missing_value_counts_as_disagreement(self) -> None:
        tracks = _album()
        tracks[2] = replace(tracks[2], genre="")
        found = _of(_run(tracks), Check.ONE_ALBUM_ONE_VALUE)
        self.assertEqual([f.frame_key for f in found], ["TCON"])
        self.assertIn("(empty)", found[0].before)


class CompilationTest(unittest.TestCase):
    """`compilation` sets or clears TCMP when the answer is deterministic."""

    def test_various_artists_sets_tcmp(self) -> None:
        tracks = [
            replace(t, album_artist="various artists", artist=f"A{i}")
            for i, t in enumerate(_album())
        ]
        tracks[0] = replace(tracks[0], compilation="1")
        found = _of(_run(tracks), Check.COMPILATION)
        self.assertEqual(_pairs(found), [("", "1"), ("", "1")])
        self.assertEqual(found[0].frame_key, "TCMP")
        self.assertIs(found[0].action, Action.FIX)

    def test_padded_flag_is_normalized(self) -> None:
        tracks = [replace(t, album_artist="Various Artists") for t in _album(1)]
        tracks[0] = replace(tracks[0], compilation=" 1 ")
        self.assertEqual(_pairs(_of(_run(tracks), Check.COMPILATION)), [(" 1 ", "1")])

    def test_mixed_artists_without_album_artist_sets_tcmp(self) -> None:
        tracks = [
            replace(t, album_artist="", artist=f"A{i}") for i, t in enumerate(_album())
        ]
        found = _of(_run(tracks), Check.COMPILATION)
        self.assertEqual(len(found), 3)

    def test_unanimous_zero_with_mixed_artists_is_left(self) -> None:
        tracks = [
            replace(t, album_artist="", artist=f"A{i}", compilation="0")
            for i, t in enumerate(_album())
        ]
        self.assertEqual(_of(_run(tracks), Check.COMPILATION), [])

    def test_single_artist_album_clears_tcmp(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], compilation="1")
        tracks[1] = replace(tracks[1], compilation="0")
        found = _of(_run(tracks), Check.COMPILATION)
        self.assertEqual(_pairs(found), [("1", ""), ("0", "")])

    def test_mixed_artists_under_named_album_artist_is_undecided(self) -> None:
        tracks = _album()
        tracks[0] = replace(tracks[0], artist="Guest")
        self.assertEqual(_of(_run(tracks), Check.COMPILATION), [])


_TEXT = st.text(max_size=12)
_SNAPSHOTS = st.builds(
    ac.TrackTagSnapshot,
    rel_path=_TEXT,
    filename=_TEXT,
    title=_TEXT,
    artist=st.sampled_from(["Band", "Other", ""]) | _TEXT,
    album_artist=st.sampled_from(["Band", "Various Artists", ""]),
    album=_TEXT,
    track_raw=st.sampled_from(["1", "2/3", "0", "x", "", "10/10"]) | _TEXT,
    disc_raw=st.sampled_from(["", "1", "2/2", "z"]) | _TEXT,
    year=_TEXT,
    genre=_TEXT,
    compilation=st.sampled_from(["", "0", "1", " 1 "]),
)


class AlbumFuzzTest(unittest.TestCase):
    """Hypothesis fuzz test: the album checker never crashes and stays well-formed."""

    @given(st.lists(_SNAPSHOTS, max_size=6), _TEXT, st.none() | _TEXT, st.booleans())
    def test_fuzz_check_album_consistency(
        self,
        tracks: list[ac.TrackTagSnapshot],
        album_dir: str,
        artist_dir: str | None,
        rename: bool,
    ) -> None:
        rules = _rules(rename_tracks=rename)
        found = ac.check_album_consistency(
            album_dir, artist_dir, tracks, rules, _KEYS_ONLY
        )
        for finding in found:
            self.assertIsNot(finding.action, Action.IGNORE)
            if finding.after is None:
                self.assertIs(finding.action, Action.REPORT)
            if finding.check in cr.REPORT_ONLY_CHECKS:
                self.assertIsNone(finding.after)
            if finding.check is Check.FILENAMES and finding.after is not None:
                self.assertFalse(_UNSAFE & set(finding.after))


#: Frames whose `fix` findings a convergence pass writes back into the snapshots.
_WRITES: dict[str, str] = {
    "TPE1": "artist",
    "TRCK": "track_raw",
    "TPOS": "disc_raw",
    "TCMP": "compilation",
}
#: Passes within which applying every fix must reach a fixed point.
_MAX_PASSES = 4


def _fixes(tracks: list[ac.TrackTagSnapshot]) -> list[ac.AlbumFinding]:
    """Return the tag `fix` findings of one checker pass (each carries a target)."""
    found = ac.check_album_consistency("d", None, tracks, _rules(), _KEYS_ONLY)
    fixes = [f for f in found if f.action is Action.FIX and f.frame_key in _WRITES]
    assert all(f.after is not None for f in fixes), fixes
    return fixes


class ConvergenceTest(unittest.TestCase):
    """Applying every tag fix and re-running reaches a fixed point quickly."""

    @given(st.lists(_SNAPSHOTS, max_size=6))
    def test_fix_findings_converge(self, raw: list[ac.TrackTagSnapshot]) -> None:
        tracks = [replace(t, rel_path=str(i)) for i, t in enumerate(raw)]
        for _ in range(_MAX_PASSES):
            fixes = _fixes(tracks)
            if not fixes:
                return
            for f in fixes:
                index = int(f.rel_path or "")
                field = _WRITES[f.frame_key or ""]
                tracks[index] = replace(tracks[index], **{field: f.after or ""})
        self.assertEqual(_fixes(tracks), [])


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
