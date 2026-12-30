"""Integration and unit tests for configurable `[naming]` behavior in album checks.

Covers custom `track_filename` templates, preserved 3-digit width on 100+ track albums
with the default template, `fold_typable = false` on track filenames and folder names,
custom `album_folder` formatting (read-only), custom `compilation_artist` in
`artist_album_artist` and `compilation` checks, and `plan_album_consistency` wiring.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import mp3_fixtures as mf  # noqa: E402 - sibling test helper
import ts_album_checks as ac  # noqa: E402 - import follows ts_located bootstrap
import ts_album_names as an  # noqa: E402 - import follows ts_located bootstrap
import ts_chars as tc  # noqa: E402 - import follows ts_located bootstrap
import ts_consistency as con  # noqa: E402 - import follows ts_located bootstrap
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_inspect as ti  # noqa: E402 - import follows ts_located bootstrap
import ts_naming_rules as nr  # noqa: E402 - import follows ts_located bootstrap
import ts_rules as tr  # noqa: E402 - import follows ts_located bootstrap
from ts_char_types import CharPreset  # noqa: E402 - import follows ts_located bootstrap

_KEYS_ONLY = tc.rules_for_preset(CharPreset.KEYS_ONLY)
Check = cr.ConsistencyCheck
Action = cr.CheckAction


def _snap(num: int, **fields: str) -> ac.TrackTagSnapshot:
    """Return a clean track snapshot for track *num* of a two-track album."""
    name = f"{num:02d} - Band - Song {num}.mp3"
    base = ac.TrackTagSnapshot(
        name,
        name,
        f"Song {num}",
        "Band",
        "Band",
        "Record",
        f"{num:02d}/02",
        "1/1",
        "2024",
        "Rock",
        "",
    )
    return replace(base, **fields)


def _rules(*, rename_tracks: bool = True) -> cr.ConsistencyRules:
    return cr.parse_consistency_section({"rename_tracks": rename_tracks})


class CustomTrackFilenameTest(unittest.TestCase):
    """Custom `track_filename` templates and default 100+ track width preservation."""

    def test_custom_track_filename_renders_all_supported_fields(self) -> None:
        naming = nr.NamingRules(
            track_filename="{disc}-{track:02d} - {album_artist} - {album} ({year}) - {title}.mp3"
        )
        tracks = [
            _snap(
                1,
                filename="old.mp3",
                album_artist="Main/Act",
                album="My: Album",
                year="2024-05-01",
                disc_raw="2/3",
            ),
            _snap(2, disc_raw="1/3"),
        ]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        renames = {
            f.rel_path: f
            for f in found
            if f.check is Check.FILENAMES and f.rel_path is not None
        }
        self.assertEqual(
            renames["01 - Band - Song 1.mp3"].after,
            "2-01 - Main-Act - My - Album (2024) - Song 1.mp3",
        )
        self.assertIs(renames["01 - Band - Song 1.mp3"].action, Action.FIX)

    def test_custom_template_without_artist_allows_empty_artist(self) -> None:
        naming = nr.NamingRules(track_filename="{track:02d} - {title}.mp3")
        tracks = [_snap(1, filename="x.mp3", artist="")]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        renames = [f for f in found if f.check is Check.FILENAMES and f.rel_path]
        self.assertEqual(renames[0].after, "01 - Song 1.mp3")

    def test_custom_template_with_empty_referenced_field_yields_notice(self) -> None:
        naming = nr.NamingRules(track_filename="{track:02d} - {album} - {title}.mp3")
        tracks = [_snap(1, filename="x.mp3", album="???")]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        renames = [f for f in found if f.check is Check.FILENAMES and f.rel_path]
        self.assertEqual(len(renames), 1)
        self.assertIsNone(renames[0].after)
        self.assertIs(renames[0].action, Action.REPORT)

    def test_default_template_preserves_three_digit_padding_on_100_track_album(
        self,
    ) -> None:
        tracks = [_snap(n, filename="x.mp3", track_raw=str(n)) for n in range(1, 101)]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, nr.NamingRules()
        )
        renames = [f for f in found if f.check is Check.FILENAMES and f.rel_path]
        self.assertEqual(renames[0].after, "001 - Band - Song 1.mp3")


class FoldTypableTest(unittest.TestCase):
    """`fold_typable = false` preserves untypable chars while stripping illegal ones."""

    def test_fold_typable_false_keeps_accents_and_strips_illegal_chars(self) -> None:
        self.assertEqual(
            an.sanitize_filename_part("Café/Noir?", _KEYS_ONLY, fold_typable=False),
            "Café-Noir",
        )
        naming = nr.NamingRules(fold_typable=False)
        track = _snap(1, filename="x.mp3", artist="Café", title="Naïve: Song?")
        found = ac.check_album_consistency(
            "Récord",
            "Bänd",
            [replace(track, album="Récord")],
            _rules(),
            _KEYS_ONLY,
            naming,
        )
        file_findings = [f for f in found if f.check is Check.FILENAMES]
        self.assertEqual(len(file_findings), 1)
        self.assertEqual(file_findings[0].after, "01 - Café - Naïve - Song.mp3")


class AlbumFolderNamingTest(unittest.TestCase):
    """Custom `album_folder` template is read-only and formats with album metadata."""

    def test_custom_album_folder_matches_and_notices_mismatch(self) -> None:
        naming = nr.NamingRules(album_folder="({year}) {album}")
        tracks = [_snap(1), _snap(2)]
        clean = ac.check_album_consistency(
            "(2024) Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        self.assertEqual([f for f in clean if f.check is Check.FILENAMES], [])

        mismatch = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        notices = [
            f for f in mismatch if f.check is Check.FILENAMES and f.rel_path is None
        ]
        self.assertEqual(len(notices), 1)
        self.assertIsNone(notices[0].after)
        self.assertIs(notices[0].action, Action.REPORT)
        self.assertIn("(2024) Record", notices[0].message)

    def test_custom_album_folder_skips_when_referenced_metadata_disagrees(self) -> None:
        naming = nr.NamingRules(album_folder="({year}) {album}")
        tracks = [_snap(1, year="2023"), _snap(2, year="2024")]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        notices = [
            f for f in found if f.check is Check.FILENAMES and f.rel_path is None
        ]
        self.assertEqual(notices, [])

    def test_custom_album_folder_unusable_non_album_field_names_that_field(
        self,
    ) -> None:
        naming = nr.NamingRules(album_folder="{artist} - {album}")
        found = an.check_folder_names(
            "Record",
            "Band",
            frozenset({"Record"}),
            _KEYS_ONLY,
            naming=naming,
            artist="???",
        )
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0].after)
        self.assertIn("artist", found[0].message)
        self.assertNotIn("TALB", found[0].message)


class CustomCompilationArtistTest(unittest.TestCase):
    """Custom `compilation_artist` drives `artist_album_artist` and `compilation`."""

    def test_custom_compilation_artist_sets_tcmp_and_skips_artist_alignment(
        self,
    ) -> None:
        naming = nr.NamingRules(compilation_artist="VA")
        tracks = [
            _snap(1, album_artist="va", artist="Artist A"),
            _snap(2, album_artist="va", artist="Artist B"),
        ]
        found = ac.check_album_consistency(
            "Record", "VA", tracks, _rules(), _KEYS_ONLY, naming
        )
        self.assertEqual([f for f in found if f.check is Check.ARTIST_ALBUM_ARTIST], [])
        comp = [f for f in found if f.check is Check.COMPILATION]
        self.assertEqual([(f.before, f.after) for f in comp], [("", "1"), ("", "1")])


class ConsistencyOrchestratorNamingTest(unittest.TestCase):
    """`plan_album_consistency` threads `rules.naming` into album checks."""

    def test_plan_album_consistency_uses_rules_naming(self) -> None:
        rules = tr.parse_rules(
            "schema = 1\n"
            "[consistency]\n"
            "rename_tracks = true\n"
            "[naming]\n"
            'track_filename = "{track:02d} {title}.mp3"\n'
            'album_folder = "({year}) {album}"\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Band" / "Wrong Folder"
            album.mkdir(parents=True)
            track = album / "old.mp3"
            mf.write_mp3(
                track,
                frames={
                    "TIT2": "Hello",
                    "TPE1": "Band",
                    "TPE2": "Band",
                    "TALB": "Record",
                    "TRCK": "01/01",
                    "TDRC": "2024",
                },
            )
            inspected = [ti.inspect_track(track, rules)]
            plan = con.plan_album_consistency(album, inspected, rules)
            self.assertEqual(plan.renames, (("old.mp3", "01 Hello.mp3"),))
            self.assertTrue(any("(2024) Record" in n for n in plan.notices))

    def test_year_prefixed_track_filename_does_not_flag_leading_number(self) -> None:
        naming = nr.NamingRules(track_filename="{year} - {track:02d} - {title}.mp3")
        tracks = [
            _snap(
                1,
                filename="2024 - 01 - Song 1.mp3",
                rel_path="2024 - 01 - Song 1.mp3",
            ),
            _snap(
                2,
                filename="2024 - 02 - Song 2.mp3",
                rel_path="2024 - 02 - Song 2.mp3",
            ),
        ]
        found = ac.check_album_consistency(
            "Record", "Band", tracks, _rules(), _KEYS_ONLY, naming
        )
        self.assertEqual([f for f in found if f.check is Check.NUMBERING], [])


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
