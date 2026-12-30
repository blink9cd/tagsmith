"""Unit and Hypothesis property tests for `ts_album_names`.

Covers the D2 track name builder, filename-part sanitization (unsafe characters,
control characters, folding and `keep_values`), the per-track filename check (mismatch,
empty parts, the 255-byte limit, residual untypable characters outside `keep_values`),
the read-only folder-name notices, the `filenames` results of `check_album_consistency`
(the `rename_tracks` gate, re-exports), and fuzzing of the sanitizer.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import dataclass, replace
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_album_names",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_album_names")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_album_checks as ac  # noqa: E402 - import follows ts_located bootstrap
import ts_album_names as an  # noqa: E402 - import follows ts_located bootstrap
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_chars as tc  # noqa: E402 - import follows ts_located bootstrap
from ts_char_types import (  # noqa: E402 - import follows ts_located bootstrap
    CharAction,
    CharKind,
    CharPreset,
    CharRules,
)

#: Folds every untypable kind, so names come out plain ASCII.
_KEYS_ONLY = tc.rules_for_preset(CharPreset.KEYS_ONLY)
#: Keeps accents but reports them, so a residual untypable character stays visible.
_REPORT_ACCENTS = tc.rules_for_preset(
    CharPreset.KEYS_ONLY, overrides={CharKind.ACCENTS: CharAction.REPORT}
)
#: Characters a filename must never carry.
_UNSAFE = frozenset('/\\:*?"<>|')


@dataclass(frozen=True)
class _Track:
    """Minimal `NamedTrack` stand-in."""

    filename: str
    artist: str = "Band"
    title: str = "Song"
    rel_path: str = "sub/track.mp3"


#: Keeps two accented names exactly as written, and reports other accents.
_KEEP = tc.rules_for_preset(
    CharPreset.KEYS_ONLY,
    overrides={CharKind.ACCENTS: CharAction.REPORT},
    keep_values=frozenset({"Bänd", "Café"}),
)


def _snap(num: int, **fields: str) -> ac.TrackTagSnapshot:
    """Return a clean snapshot of track *num* of a three-track album."""
    name = f"{num:02d} - Band - Song {num}.mp3"
    base = ac.TrackTagSnapshot(
        name,
        name,
        f"Song {num}",
        "Band",
        "Band",
        "Record",
        f"{num:02d}/03",
        "",
        "2001",
        "Rock",
        "",
    )
    return replace(base, **fields)


def _filenames(
    tracks: list[ac.TrackTagSnapshot],
    rules: cr.ConsistencyRules | None = None,
    album_dir: str = "Record",
    artist_dir: str | None = "Band",
    char_rules: CharRules = _KEYS_ONLY,
) -> list[ac.AlbumFinding]:
    """Return the `filenames` findings of one album-checker run."""
    rules = rules or cr.parse_consistency_section({})
    found = ac.check_album_consistency(album_dir, artist_dir, tracks, rules, char_rules)
    return [f for f in found if f.check is cr.ConsistencyCheck.FILENAMES]


class TrackNameTest(unittest.TestCase):
    """`expected_track_filename` and `track_width` build D2 names."""

    def test_expected_name_uses_d2_pattern(self) -> None:
        name = an.expected_track_filename(3, 2, "Band", "Song", _KEYS_ONLY)
        self.assertEqual(name, "03 - Band - Song.mp3")

    def test_expected_name_honors_width(self) -> None:
        name = an.expected_track_filename(7, 3, "B", "S", _KEYS_ONLY)
        self.assertEqual(name, "007 - B - S.mp3")

    def test_expected_name_rejects_bad_width_or_number(self) -> None:
        with self.assertRaises(ValueError):
            an.expected_track_filename(1, 1, "B", "S", _KEYS_ONLY)
        with self.assertRaises(ValueError):
            an.expected_track_filename(0, 2, "B", "S", _KEYS_ONLY)

    def test_track_width_is_at_least_two(self) -> None:
        self.assertEqual([an.track_width(n) for n in (1, 99, 100)], [2, 2, 3])


class SanitizeTest(unittest.TestCase):
    """`sanitize_filename_part` replaces unsafe characters cleanly and folds."""

    def test_unsafe_characters_are_replaced_cleanly(self) -> None:
        cases = {
            "AC/DC": "AC-DC",
            "Back\\Slash": "Back-Slash",
            "Title: Part Two": "Title - Part Two",
            "12:30": "12-30",
            "Why?": "Why",
            'Say "Hi" <now> | *ok*': "Say Hi now - ok",
            "Tab\tand\x00nul": "Tab and nul",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(an.sanitize_filename_part(raw, _KEYS_ONLY), expected)

    def test_untypable_characters_are_folded(self) -> None:
        text = "Café ‘Noir’ “AC／DC”"
        self.assertEqual(
            an.sanitize_filename_part(text, _KEYS_ONLY), "Cafe 'Noir' AC-DC"
        )

    def test_keep_values_are_not_folded(self) -> None:
        keep = tc.rules_for_preset(
            CharPreset.KEYS_ONLY, keep_values=frozenset({"Café"})
        )
        self.assertEqual(an.sanitize_filename_part("Café", keep), "Café")


class TrackFilenameCheckTest(unittest.TestCase):
    """`check_track_filename` compares a name with D2 and notes leftovers."""

    def _check(
        self, track: _Track, rules: CharRules = _KEYS_ONLY
    ) -> list[an.NameFinding]:
        return an.check_track_filename(track, 1, 2, cr.CheckAction.FIX, rules)

    def test_matching_name_has_no_finding(self) -> None:
        self.assertEqual(self._check(_Track("01 - Band - Song.mp3")), [])

    def test_nfd_filename_matching_nfc_tags_is_clean(self) -> None:
        """R26: an NFD filesystem name equal to the NFC expected name is no finding."""
        nfd = "01 - Band - Cafe\u0301.mp3"
        track = _Track(nfd, title="Caf\u00e9")
        self.assertEqual(self._check(track, _KEEP), [])

    def test_mismatch_carries_target_and_given_action(self) -> None:
        found = self._check(_Track("song.mp3"))
        self.assertEqual(
            found,
            [
                an.NameFinding(
                    "sub/track.mp3",
                    "song.mp3",
                    "01 - Band - Song.mp3",
                    cr.CheckAction.FIX,
                    "filename should be 01 - Band - Song.mp3",
                )
            ],
        )

    def test_unsafe_and_untypable_title_is_sanitized(self) -> None:
        found = self._check(_Track("x.mp3", title="Où/When?"))
        self.assertEqual(found[0].after, "01 - Band - Ou-When.mp3")

    def test_empty_part_is_a_notice_without_target(self) -> None:
        for track in (_Track("x.mp3", title="???"), _Track("x.mp3", artist=" ")):
            with self.subTest(track=track):
                found = self._check(track)
                self.assertEqual(len(found), 1)
                self.assertIsNone(found[0].after)
                self.assertIs(found[0].action, cr.CheckAction.REPORT)

    def test_residual_untypable_name_is_noticed(self) -> None:
        # Accents fold in names whatever the policy, so only a no-fold character stays.
        track = _Track("01 - Band - Song \u6771.mp3", title="Song \u6771")
        found = self._check(track, _REPORT_ACCENTS)
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0].after)
        self.assertIn("untypable", found[0].message)

    def test_kept_part_raises_no_notice(self) -> None:
        track = _Track("01 - Café - Song.mp3", artist="Café")
        self.assertEqual(self._check(track, _KEEP), [])

    def test_unkept_part_beside_kept_part_is_noticed(self) -> None:
        filename = "01 - Café - Creme \u6771.mp3"
        track = _Track(filename, artist="Café", title="Crème \u6771")
        found = self._check(track, _KEEP)
        self.assertEqual([(f.before, f.after) for f in found], [(track.filename, None)])

    def test_name_of_exactly_255_bytes_is_still_a_rename(self) -> None:
        found = self._check(_Track("01.mp3", title="x" * 239))
        self.assertEqual(len((found[0].after or "").encode("utf-8")), 255)
        self.assertIs(found[0].action, cr.CheckAction.FIX)

    def test_name_over_255_bytes_is_a_notice_not_a_rename(self) -> None:
        for title in ("x" * 240, "\u6771" * 80):
            with self.subTest(title=title[:1]):
                found = self._check(_Track("01.mp3", title=title), _REPORT_ACCENTS)
                self.assertEqual(len(found), 1)
                self.assertIsNone(found[0].after)
                self.assertIs(found[0].action, cr.CheckAction.REPORT)
                self.assertIn("255", found[0].message)


class FolderNamesTest(unittest.TestCase):
    """Folder-name notices are read-only: they never carry a target or a track."""

    def _notices(
        self,
        album_dir: str = "Record",
        artist_dir: str | None = "Band",
        albums: frozenset[str] = frozenset({"Record"}),
    ) -> list[an.NameFinding]:
        found = an.check_folder_names(album_dir, artist_dir, albums, _REPORT_ACCENTS)
        for finding in found:
            self.assertIsNone(finding.after)
            self.assertIsNone(finding.rel_path)
            self.assertIs(finding.action, cr.CheckAction.REPORT)
        return found

    def test_clean_folders_have_no_notice(self) -> None:
        self.assertEqual(self._notices(), [])

    def test_album_folder_mismatching_talb_is_noticed(self) -> None:
        self.assertEqual([f.before for f in self._notices("Recrod")], ["Recrod"])

    def test_album_folder_matching_sanitized_talb_is_clean(self) -> None:
        self.assertEqual(self._notices("Yes-No", albums=frozenset({"Yes/No"})), [])

    def test_disagreeing_or_empty_talb_skips_comparison(self) -> None:
        self.assertEqual(self._notices("X", albums=frozenset({"A", "B"})), [])
        self.assertEqual(self._notices("X", albums=frozenset({""})), [])

    def test_untypable_folder_names_are_noticed(self) -> None:
        found = self._notices("Récord", "Bänd", frozenset({"Récord"}))
        self.assertEqual(
            [(f.before, f.message) for f in found],
            [
                (
                    "Récord",
                    'album folder "Récord" differs from TALB; expected "Record"',
                ),
                ("Récord", "album folder has untypable characters"),
                ("Bänd", "artist folder has untypable characters"),
            ],
        )

    def test_album_notice_names_the_expected_folder(self) -> None:
        found = self._notices("Recrod", albums=frozenset({"Yes/No"}))
        self.assertIn("Yes-No", found[0].message)

    def test_unusable_talb_is_named_not_left_blank(self) -> None:
        found = self._notices("Record", albums=frozenset({"???"}))
        self.assertEqual([f.before for f in found], ["Record"])
        self.assertIn("no usable folder name", found[0].message)

    def test_kept_folder_names_raise_no_notice(self) -> None:
        found = an.check_folder_names("Café", "Bänd", frozenset({"Café"}), _KEEP)
        self.assertEqual(found, [])

    def test_missing_artist_folder_is_skipped(self) -> None:
        self.assertEqual(self._notices(artist_dir=None), [])


#: The no-`[characters]` default: every kind reports, none folds a tag value.
_REPORT_ONLY = CharRules(
    preset=CharPreset.KEYS_ONLY,
    actions={kind: CharAction.REPORT for kind in CharKind},
)
#: Ignores quotes, dashes and accents in tag values entirely.
_MAC = tc.rules_for_preset(CharPreset.MAC_KEYBOARD)


class TypableNamesTest(unittest.TestCase):
    """Regression: names are built from fully folded text whatever `[characters]` says.

    Under non-fix character rules a curly apostrophe, a U+2010 hyphen or an ellipsis
    once reached the expected filename, so a typable name was renamed to an untypable
    one and then noticed as keeping untypable characters.
    """

    def test_typable_name_is_not_renamed_to_curly_apostrophe(self) -> None:
        track = _Track(
            "04 - A - My Heroine (It's Not Over).mp3",
            artist="A",
            title="My Heroine (It\u2019s Not Over)",
        )
        for rules in (_REPORT_ONLY, _MAC):
            with self.subTest(preset=rules.preset):
                found = an.check_track_filename(track, 4, 2, cr.CheckAction.FIX, rules)
                self.assertEqual(found, [])

    def test_ellipsis_and_hyphen_fold_in_expected_name(self) -> None:
        for rules in (_REPORT_ONLY, _MAC):
            with self.subTest(preset=rules.preset):
                name = an.expected_track_filename(
                    1, 2, "Re\u2010Do", "Soul Survivor (\u20262012)", rules
                )
                self.assertEqual(name, "01 - Re-Do - Soul Survivor (...2012).mp3")

    def test_accents_fold_in_names_under_report(self) -> None:
        self.assertEqual(an.sanitize_filename_part("Caf\u00e9", _REPORT_ONLY), "Cafe")

    def test_unmappable_character_is_still_noticed(self) -> None:
        track = _Track("01 - Band - Song \u6771.mp3", title="Song \u6771")
        found = an.check_track_filename(track, 1, 2, cr.CheckAction.FIX, _REPORT_ONLY)
        self.assertEqual(
            [(f.after, f.message) for f in found],
            [(None, "filename keeps untypable characters")],
        )

    def test_folder_expectation_uses_the_same_folding(self) -> None:
        talb = frozenset({"It\u2019s Here \u2026"})
        for rules in (_REPORT_ONLY, _MAC):
            with self.subTest(preset=rules.preset):
                found = an.check_folder_names("It's Here ...", "Band", talb, rules)
                self.assertEqual(found, [])
                found = an.check_folder_names("Wrong", "Band", talb, rules)
                self.assertIn('expected "It\'s Here ..."', found[0].message)


class AlbumFilenamesTest(unittest.TestCase):
    """`check_album_consistency` plans renames only under `fix` plus `rename_tracks`."""

    def _misnamed(self) -> list[ac.TrackTagSnapshot]:
        return [_snap(1, filename="1 band song.mp3"), _snap(2), _snap(3)]

    def test_default_reports_expected_name(self) -> None:
        found = _filenames(self._misnamed())
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].before, "1 band song.mp3")
        self.assertEqual(found[0].after, "01 - Band - Song 1.mp3")
        self.assertIsNone(found[0].frame_key)
        self.assertIs(found[0].action, cr.CheckAction.REPORT)

    def test_fix_without_rename_tracks_still_reports(self) -> None:
        rules = cr.parse_consistency_section({"filenames": "fix"})
        found = _filenames(self._misnamed(), rules)
        self.assertIs(found[0].action, cr.CheckAction.REPORT)

    def test_rename_tracks_plans_rename(self) -> None:
        rules = cr.parse_consistency_section({"rename_tracks": True})
        found = _filenames(self._misnamed(), rules)
        self.assertIs(found[0].action, cr.CheckAction.FIX)
        self.assertEqual(found[0].after, "01 - Band - Song 1.mp3")

    def test_hundred_track_disc_names_use_width_three(self) -> None:
        tracks = [_snap(n, filename="x.mp3", track_raw=str(n)) for n in range(1, 101)]
        self.assertEqual(_filenames(tracks)[0].after, "001 - Band - Song 1.mp3")

    def test_unparseable_track_number_gets_no_name(self) -> None:
        tracks = [_snap(1, track_raw="x"), _snap(2), _snap(3)]
        self.assertEqual(_filenames(tracks), [])

    def test_folder_notice_stays_report_under_rename_tracks(self) -> None:
        rules = cr.parse_consistency_section({"rename_tracks": True})
        tracks = [_snap(1), _snap(2), _snap(3)]
        found = _filenames(tracks, rules, "Recrod", "Bänd", _REPORT_ACCENTS)
        self.assertEqual(
            [(f.before, f.after, f.rel_path, f.action) for f in found],
            [
                ("Recrod", None, None, cr.CheckAction.REPORT),
                ("Bänd", None, None, cr.CheckAction.REPORT),
            ],
        )

    def test_kept_artist_name_raises_no_notice(self) -> None:
        name = "01 - Bänd - Halo.mp3"
        track = _snap(1, artist="Bänd", album_artist="Bänd", title="Halo")
        found = _filenames(
            [replace(track, filename=name)], None, "Record", "Bänd", _KEEP
        )
        self.assertEqual(found, [])

    def test_reexported_helpers_are_the_names_module_ones(self) -> None:
        self.assertIs(ac.sanitize_filename_part, an.sanitize_filename_part)
        self.assertIs(ac.expected_track_filename, an.expected_track_filename)

    def test_album_folder_notice_compares_nfc_forms(self) -> None:
        import unicodedata

        import ts_rules as tr

        nfc_name = "Café"
        nfd_name = unicodedata.normalize("NFD", nfc_name)
        rules = tr.parse_rules("schema = 1\n[naming]\nfold_typable = false\n")
        found = an.check_folder_names(
            nfd_name, None, {nfc_name}, rules.characters, naming=rules.naming
        )
        self.assertEqual(found, [])


class NamesFuzzTest(unittest.TestCase):
    """Hypothesis fuzz test: sanitizing never crashes and is safe and idempotent."""

    @given(st.text(max_size=40))
    def test_fuzz_sanitize_filename_part(self, text: str) -> None:
        out = an.sanitize_filename_part(text, _KEYS_ONLY)
        self.assertFalse(_UNSAFE & set(out))
        self.assertEqual(out, out.strip())
        self.assertTrue(all(ord(ch) >= 0x20 for ch in out))
        self.assertEqual(an.sanitize_filename_part(out, _KEYS_ONLY), out)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
