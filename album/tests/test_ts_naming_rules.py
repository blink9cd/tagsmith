"""Unit and Hypothesis property tests for `ts_naming_rules` and `[naming]` in `ts_rules`.

Covers default values, valid custom templates, digest stability (unchanged when default,
changed when custom), validation errors (unknown keys, bad types, empty strings, bad
format syntax, unknown/positional placeholders, path separators, `..`, non-`.mp3`
`track_filename`), and fuzzing of `parse_naming_rules`.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_naming_rules",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_naming_rules")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_errors as te  # noqa: E402 - import follows ts_located bootstrap
import ts_naming_rules as nr  # noqa: E402 - import follows ts_located bootstrap
import ts_rules as tr  # noqa: E402 - import follows ts_located bootstrap


class NamingRulesParseTest(unittest.TestCase):
    """Parsing, defaults, and digest behavior for the optional `[naming]` table."""

    def test_defaults_and_reexport(self) -> None:
        self.assertIs(tr.NamingRules, nr.NamingRules)
        rules = tr.default_rules()
        self.assertEqual(rules.naming, nr.NamingRules())
        self.assertEqual(
            rules.naming.track_filename, "{track:02d} - {artist} - {title}.mp3"
        )
        self.assertEqual(rules.naming.album_folder, "{album}")
        self.assertEqual(rules.naming.artist_folder, "{artist}")
        self.assertEqual(rules.naming.disc_folder, "Disc {disc}")
        self.assertEqual(rules.naming.compilation_artist, "Various Artists")
        self.assertTrue(rules.naming.fold_typable)

    def test_default_naming_table_preserves_historical_digest(self) -> None:
        omitted = tr.parse_rules("schema = 1\n")
        explicit_defaults = tr.parse_rules(
            "schema = 1\n"
            "[naming]\n"
            'track_filename = "{track:02d} - {artist} - {title}.mp3"\n'
            'album_folder = "{album}"\n'
            'artist_folder = "{artist}"\n'
            'disc_folder = "Disc {disc}"\n'
            'compilation_artist = "Various Artists"\n'
            "fold_typable = true\n"
        )
        empty_table = tr.parse_rules("schema = 1\n[naming]\n")
        self.assertEqual(omitted.digest, explicit_defaults.digest)
        self.assertEqual(omitted.digest, empty_table.digest)

    def test_custom_naming_options_parse_and_change_digest(self) -> None:
        base = tr.parse_rules("schema = 1\n")
        custom = tr.parse_rules(
            "schema = 1\n"
            "[naming]\n"
            'track_filename = "{disc}-{track:02d} {title}.MP3"\n'
            'album_folder = "({year}) {album}"\n'
            'artist_folder = "{album_artist}"\n'
            'disc_folder = "CD {disc} of {disc_total}"\n'
            'compilation_artist = "VA"\n'
            "fold_typable = false\n"
        )
        self.assertEqual(custom.naming.track_filename, "{disc}-{track:02d} {title}.MP3")
        self.assertEqual(custom.naming.album_folder, "({year}) {album}")
        self.assertEqual(custom.naming.artist_folder, "{album_artist}")
        self.assertEqual(custom.naming.disc_folder, "CD {disc} of {disc_total}")
        self.assertEqual(custom.naming.compilation_artist, "VA")
        self.assertFalse(custom.naming.fold_typable)
        self.assertNotEqual(base.digest, custom.digest)

    def test_invalid_naming_sections_raise_config_error(self) -> None:
        bad_cases = (
            'schema = 1\nnaming = "bad"\n',
            'schema = 1\n[naming]\nunknown = "x"\n',
            'schema = 1\n[naming]\ntrack_filename = ""\n',
            'schema = 1\n[naming]\ntrack_filename = "   "\n',
            "schema = 1\n[naming]\ntrack_filename = 123\n",
            'schema = 1\n[naming]\nalbum_folder = ""\n',
            'schema = 1\n[naming]\nartist_folder = ""\n',
            'schema = 1\n[naming]\ndisc_folder = ""\n',
            'schema = 1\n[naming]\ncompilation_artist = ""\n',
            "schema = 1\n[naming]\ncompilation_artist = 42\n",
            'schema = 1\n[naming]\nfold_typable = "true"\n',
            "schema = 1\n[naming]\nfold_typable = 1\n",
            'schema = 1\n[naming]\ntrack_filename = "{track:02d} - {title}.flac"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:bad}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{unclosed.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{unknown}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{0}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "sub/{title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "sub\\\\{title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "..{title}.mp3"\n',
            'schema = 1\n[naming]\nalbum_folder = "{artist}/{album}"\n',
            'schema = 1\n[naming]\nartist_folder = "../{artist}"\n',
            'schema = 1\n[naming]\ndisc_folder = "Disc\\\\{disc}"\n',
        )
        for text in bad_cases:
            with self.subTest(text=text):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)

    def test_templates_reject_disallowed_placeholders_and_traversal(self) -> None:
        bad_cases = (
            'schema = 1\n[naming]\ntrack_filename = "{artist.__class__}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{artist.x}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{artist[0]}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track[0]}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:{artist.__class__}}.mp3"\n',
            'schema = 1\n[naming]\nalbum_folder = "{title}"\n',
            'schema = 1\n[naming]\nalbum_folder = "{title} - {album}"\n',
            'schema = 1\n[naming]\nalbum_folder = "{track} - {album}"\n',
            'schema = 1\n[naming]\nalbum_folder = "{disc} - {album}"\n',
            'schema = 1\n[naming]\nartist_folder = "{album}"\n',
            'schema = 1\n[naming]\nartist_folder = "{title}"\n',
            'schema = 1\n[naming]\ndisc_folder = "{album}"\n',
            'schema = 1\n[naming]\ndisc_folder = "{artist} {disc}"\n',
            'schema = 1\n[naming]\ndisc_folder = "{track}"\n',
            'schema = 1\n[naming]\ntrack_filename = "{artist!r} - {title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{artist!s} - {title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:02d}: {title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:02d}*{title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:02d}\\u0007{title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:0999d} - {title}.mp3"\n',
            'schema = 1\n[naming]\ntrack_filename = "{track:*>2d} - {title}.mp3"\n',
        )
        for text in bad_cases:
            with self.subTest(text=text):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)


_VALID_NAMING_KEYS = (
    "track_filename",
    "album_folder",
    "artist_folder",
    "disc_folder",
    "compilation_artist",
    "fold_typable",
)


class NamingRulesFuzzTest(unittest.TestCase):
    """Hypothesis property tests for `parse_naming_rules`."""

    @given(
        st.one_of(
            st.none(),
            st.dictionaries(
                st.sampled_from(_VALID_NAMING_KEYS),
                st.one_of(st.text(max_size=40), st.booleans(), st.integers()),
                max_size=6,
            ),
            st.dictionaries(
                st.one_of(st.sampled_from(_VALID_NAMING_KEYS), st.text(max_size=24)),
                st.one_of(st.text(max_size=40), st.booleans(), st.integers()),
                max_size=8,
            ),
        )
    )
    def test_fuzz_parse_naming_rules(self, raw: object) -> None:
        try:
            parsed = nr.parse_naming_rules(raw)
        except te.ConfigError:
            return
        self.assertTrue(parsed.track_filename.lower().endswith(".mp3"))
        self.assertIsInstance(parsed.fold_typable, bool)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
