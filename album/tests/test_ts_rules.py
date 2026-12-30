"""Unit and Hypothesis property tests for `ts_rules`.

Covers default rules and XDG path resolution, TOML schema validation, hard-protected
frame rejection at load time, regex compilation, character preset defaults and
per-kind overrides, digest stability, `load_rules` error paths, re-exports from
`ts_char_types`, and fuzzing of `parse_rules`.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_rules",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_rules")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_char_types as ct  # noqa: E402 - import follows ts_located bootstrap
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_errors as te  # noqa: E402 - import follows ts_located bootstrap
import ts_rules as tr  # noqa: E402 - import follows ts_located bootstrap


class ArtTableTest(unittest.TestCase):
    """The tag half accepts `[art]` and never lets it change the tag digest."""

    def test_art_table_is_accepted_and_ignored_by_the_digest(self) -> None:
        plain = tr.parse_rules('schema = 1\n[fields]\nremove = ["TENC"]\n')
        with_art = tr.parse_rules(
            'schema = 1\n[fields]\nremove = ["TENC"]\n[art]\nmin_px = 1200\n'
        )
        self.assertEqual(plain.digest, with_art.digest)

    def test_identify_table_accepted_without_changing_tag_rules_digest(self) -> None:
        plain = tr.parse_rules('schema = 1\n[fields]\nremove = ["TENC"]\n')
        with_identify = tr.parse_rules(
            'schema = 1\n[fields]\nremove = ["TENC"]\n'
            "[identify]\nenabled = true\nmin_score = 0.85\n"
        )
        self.assertEqual(plain.digest, with_identify.digest)

    def test_read_rules_text_none_for_a_missing_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            environ = {"HOME": tmp, "XDG_CONFIG_HOME": tmp}
            self.assertIsNone(tr.read_rules_text(None, environ))

    def test_read_rules_text_reads_the_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tagsmith" / "rules.toml"
            target.parent.mkdir()
            target.write_text("schema = 1\n", encoding="utf-8", newline="\n")
            environ = {"HOME": tmp, "XDG_CONFIG_HOME": tmp}
            self.assertEqual(tr.read_rules_text(None, environ), "schema = 1\n")

    def test_read_rules_text_refuses_an_explicit_missing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(te.ConfigError):
                tr.read_rules_text(Path(tmp) / "absent.toml", {})


class ReexportTest(unittest.TestCase):
    """`ts_rules` re-exports character-policy types from `ts_char_types` verbatim."""

    def test_reexports_are_identical_objects(self) -> None:
        self.assertIs(tr.CharPreset, ct.CharPreset)
        self.assertIs(tr.CharAction, ct.CharAction)
        self.assertIs(tr.CharKind, ct.CharKind)
        self.assertIs(tr.CharRules, ct.CharRules)

    def test_consistency_reexports_are_identical_objects(self) -> None:
        self.assertIs(tr.CheckAction, cr.CheckAction)
        self.assertIs(tr.ConsistencyCheck, cr.ConsistencyCheck)
        self.assertIs(tr.ConsistencyRules, cr.ConsistencyRules)
        self.assertIs(tr.CapitalizationRules, cr.CapitalizationRules)


class DefaultRulesAndPathTest(unittest.TestCase):
    """Default rules path resolution and built-in safe defaults."""

    def test_default_rules_path_uses_absolute_xdg_config_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xdg = str(Path(tmp) / "cfg")
            got = tr.default_rules_path({"XDG_CONFIG_HOME": xdg, "HOME": tmp})
            self.assertEqual(got, Path(xdg) / "tagsmith" / "rules.toml")

    def test_default_rules_path_ignores_relative_xdg_and_uses_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            got = tr.default_rules_path(
                {"XDG_CONFIG_HOME": "relative/cfg", "HOME": tmp}
            )
            self.assertEqual(got, Path(tmp) / ".config" / "tagsmith" / "rules.toml")

    def test_default_rules_path_falls_back_to_process_home(self) -> None:
        got = tr.default_rules_path({})
        self.assertEqual(got, Path.home() / ".config" / "tagsmith" / "rules.toml")

    def test_default_rules_are_safe_and_non_mutating(self) -> None:
        rules = tr.default_rules()
        self.assertEqual(rules.schema, 1)
        self.assertEqual(
            tr.DEFAULT_KEEP_FIELDS,
            ("TXXX:MusicBrainz *", "UFID:http://musicbrainz.org"),
        )
        self.assertEqual(rules.fields.keep, tr.DEFAULT_KEEP_FIELDS)
        self.assertEqual(rules.fields.remove, ())
        self.assertEqual(rules.fields.remove_if, ())
        self.assertEqual(rules.characters.preset, tr.CharPreset.KEYS_ONLY)
        for kind in tr.CharKind:
            self.assertEqual(rules.characters.actions[kind], tr.CharAction.REPORT)
        self.assertEqual(rules.characters.keep_values, frozenset())
        self.assertEqual(len(rules.digest), 64)


class ParseRulesValidTest(unittest.TestCase):
    """Valid `rules.toml` parsing, presets, overrides, and digest determinism."""

    def test_full_spec_rules_parse_cleanly(self) -> None:
        text = """
schema = 1

[fields]
keep = ["COMM:eng:MyNotes", "TCOM"]
remove = ["TENC", "TSSE", "PRIV:*", "TXXX:Encoder", "TXXX:*"]

[[fields.remove_if]]
key = "COMM"
pattern = "(?i)^ripped by "

[characters]
preset = "keys_only"
compatibility = "fix"
curly_quotes = "report"
dashes_ellipsis = "ignore"
invisible = "fix"
accents = "fix"
keep_values = ["Café", "Naïve"]
"""
        rules = tr.parse_rules(text)
        self.assertEqual(rules.schema, 1)
        self.assertEqual(rules.fields.keep, ("COMM:eng:MyNotes", "TCOM"))
        self.assertEqual(
            rules.fields.remove,
            ("TENC", "TSSE", "PRIV:*", "TXXX:Encoder", "TXXX:*"),
        )
        self.assertEqual(len(rules.fields.remove_if), 1)
        self.assertEqual(rules.fields.remove_if[0].key, "COMM")
        self.assertIsNotNone(rules.fields.remove_if[0].pattern.search("Ripped by X"))
        self.assertEqual(rules.characters.preset, tr.CharPreset.KEYS_ONLY)
        self.assertEqual(
            rules.characters.actions[tr.CharKind.CURLY_QUOTES], tr.CharAction.REPORT
        )
        self.assertEqual(
            rules.characters.actions[tr.CharKind.DASHES_ELLIPSIS], tr.CharAction.IGNORE
        )
        self.assertEqual(rules.characters.keep_values, frozenset({"Café", "Naïve"}))

    def test_minimal_schema_only_uses_safe_report_characters(self) -> None:
        rules = tr.parse_rules("schema = 1\n")
        self.assertEqual(rules.fields, tr.FieldRules())
        self.assertEqual(rules.characters.preset, tr.CharPreset.KEYS_ONLY)
        for kind in tr.CharKind:
            self.assertEqual(rules.characters.actions[kind], tr.CharAction.REPORT)

    def test_preset_defaults_for_all_three_presets(self) -> None:
        keys_only = tr.parse_rules('schema = 1\n[characters]\npreset = "keys_only"\n')
        for kind in tr.CharKind:
            self.assertEqual(keys_only.characters.actions[kind], tr.CharAction.FIX)

        with_accents = tr.parse_rules(
            'schema = 1\n[characters]\npreset = "keys_and_accents"\n'
        )
        self.assertEqual(
            with_accents.characters.actions[tr.CharKind.ACCENTS], tr.CharAction.IGNORE
        )
        self.assertEqual(
            with_accents.characters.actions[tr.CharKind.CURLY_QUOTES], tr.CharAction.FIX
        )

        mac = tr.parse_rules('schema = 1\n[characters]\npreset = "mac-keyboard"\n')
        self.assertEqual(mac.characters.preset, tr.CharPreset.MAC_KEYBOARD)
        self.assertEqual(
            mac.characters.actions[tr.CharKind.COMPATIBILITY], tr.CharAction.FIX
        )
        self.assertEqual(
            mac.characters.actions[tr.CharKind.INVISIBLE], tr.CharAction.FIX
        )
        self.assertEqual(
            mac.characters.actions[tr.CharKind.CURLY_QUOTES], tr.CharAction.IGNORE
        )
        self.assertEqual(
            mac.characters.actions[tr.CharKind.DASHES_ELLIPSIS], tr.CharAction.IGNORE
        )
        self.assertEqual(
            mac.characters.actions[tr.CharKind.ACCENTS], tr.CharAction.IGNORE
        )

    def test_hyphenated_kind_keys_are_accepted(self) -> None:
        text = """
schema = 1
[characters]
curly-quotes = "ignore"
dashes-ellipsis = "report"
"""
        rules = tr.parse_rules(text)
        self.assertEqual(
            rules.characters.actions[tr.CharKind.CURLY_QUOTES], tr.CharAction.IGNORE
        )
        self.assertEqual(
            rules.characters.actions[tr.CharKind.DASHES_ELLIPSIS], tr.CharAction.REPORT
        )

    def test_digest_is_deterministic_and_changes_on_rule_change(self) -> None:
        a = tr.parse_rules('schema = 1\n[fields]\nremove = ["TENC"]\n')
        b = tr.parse_rules('schema = 1\n# comment\n[fields]\nremove = ["TENC"]\n')
        c = tr.parse_rules('schema = 1\n[fields]\nremove = ["TSSE"]\n')
        self.assertEqual(a.digest, b.digest)
        self.assertNotEqual(a.digest, c.digest)


class ParseRulesValidationTest(unittest.TestCase):
    """Invalid TOML, unknown keys, protected-frame rejections, and bad regexes."""

    def test_invalid_toml_raises_config_error(self) -> None:
        with self.assertRaises(te.ConfigError):
            tr.parse_rules("schema = [unclosed")

    def test_missing_or_wrong_schema_raises_config_error(self) -> None:
        for bad in ("", "schema = 2\n", "schema = true\n", 'schema = "1"\n'):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(bad)

    def test_unknown_top_level_key_raises_config_error(self) -> None:
        with self.assertRaises(te.ConfigError):
            tr.parse_rules("schema = 1\nextra = 42\n")

    def test_fields_not_a_table_or_unknown_key_raises(self) -> None:
        for bad in (
            'schema = 1\nfields = "bad"\n',
            "schema = 1\n[fields]\nunknown = []\n",
            'schema = 1\n[fields]\nkeep = "TENC"\n',
            "schema = 1\n[fields]\nkeep = [123]\n",
            'schema = 1\n[fields]\nkeep = [""]\n',
            'schema = 1\n[fields]\nkeep = ["A*B"]\n',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(bad)

    def test_hard_protected_frames_in_remove_raise_config_error(self) -> None:
        protected = (
            "TIT2",
            "TCMP",
            "TSOA",
            "USLT",
            "APIC",
            "TXXX:MP3GAIN_MINMAX",
            "TXXX:mp3gain_undo",
            "MP3GAIN_UNDO",
            "APE:MP3GAIN_MINMAX",
            "*",
            "TIT*",
        )
        for key in protected:
            with self.subTest(key=key):
                text = f'schema = 1\n[fields]\nremove = ["{key}"]\n'
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)

    def test_hard_protected_frames_in_remove_if_raise_config_error(self) -> None:
        for key in ("TIT2", "TXXX:MP3GAIN_MINMAX", "TXXX:mp3gain_undo", "USLT"):
            with self.subTest(key=key):
                text = (
                    f'schema = 1\n[[fields.remove_if]]\nkey = "{key}"\npattern = ".*"\n'
                )
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)

    def test_invalid_remove_if_entries_raise_config_error(self) -> None:
        cases = (
            'schema = 1\n[fields]\nremove_if = "bad"\n',
            "schema = 1\n[fields]\nremove_if = [1]\n",
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\n',
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = "x"\nextra = 1\n',
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = 123\n',
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = ""\n',
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = "[unclosed"\n',
        )
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)

    def test_invalid_characters_section_raises_config_error(self) -> None:
        cases = (
            'schema = 1\ncharacters = "bad"\n',
            'schema = 1\n[characters]\nunknown = "fix"\n',
            'schema = 1\n[characters]\npreset = "nope"\n',
            "schema = 1\n[characters]\npreset = 1\n",
            'schema = 1\n[characters]\naccents = "nope"\n',
            "schema = 1\n[characters]\naccents = 1\n",
            'schema = 1\n[characters]\ncurly_quotes = "fix"\ncurly-quotes = "ignore"\n',
            'schema = 1\n[characters]\nkeep_values = "not-a-list"\n',
            "schema = 1\n[characters]\nkeep_values = [123]\n",
        )
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)


class LoadRulesTest(unittest.TestCase):
    """`load_rules` handles missing default vs explicit paths, I/O, UTF-8, and size."""

    def test_missing_default_path_returns_default_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            got = tr.load_rules(None, {"XDG_CONFIG_HOME": tmp})
            self.assertEqual(got, tr.default_rules())

    def test_existing_default_path_is_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "tagsmith" / "rules.toml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(
                'schema = 1\n[fields]\nremove = ["TENC"]\n',
                encoding="utf-8",
                newline="\n",
            )
            got = tr.load_rules(None, {"XDG_CONFIG_HOME": tmp})
            self.assertEqual(got.fields.remove, ("TENC",))

    def test_missing_explicit_path_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            with self.assertRaises(te.ConfigError):
                tr.load_rules(missing, {})

    def test_explicit_directory_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(te.ConfigError):
                tr.load_rules(Path(tmp), {})

    def test_invalid_utf8_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "rules.toml"
            bad.write_bytes(b"\xff\xfeinvalid")
            with self.assertRaises(te.ConfigError):
                tr.load_rules(bad, {})

    def test_oversized_rules_file_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "rules.toml"
            big.write_bytes(b" " * (tr.MAX_RULES_BYTES + 1))
            with self.assertRaises(te.ConfigError):
                tr.load_rules(big, {})


#: An Entry 1A `rules.toml` using every pre-1B table, parsed unmodified.
_ENTRY_1A_TOML = """
schema = 1
[fields]
keep = ["TXXX:MusicBrainz *"]
remove = ["TENC"]
[[fields.remove_if]]
key = "COMM"
pattern = "^Ripped"
[characters]
preset = "keys_and_accents"
keep_values = ["Mot\u00f6rhead"]
"""


class ConsistencyWiringTest(unittest.TestCase):
    """`[consistency]` and `[capitalization]` flow into `Rules` and its digest."""

    def test_default_rules_carry_report_only_consistency(self) -> None:
        rules = tr.default_rules()
        self.assertEqual(rules.consistency, cr.default_consistency_rules())
        self.assertEqual(rules.capitalization, cr.CapitalizationRules())

    def test_entry_1a_toml_parses_with_report_only_consistency(self) -> None:
        rules = tr.parse_rules(_ENTRY_1A_TOML)
        self.assertEqual(rules.fields.remove, ("TENC",))
        self.assertEqual(rules.consistency, cr.default_consistency_rules())
        self.assertEqual(rules.capitalization.exceptions, frozenset())

    def test_present_consistency_uses_configured_defaults(self) -> None:
        rules = tr.parse_rules('schema = 1\n[consistency]\nwhitespace = "report"\n')
        want = dict(cr.configured_consistency_defaults())
        want[cr.ConsistencyCheck.WHITESPACE] = cr.CheckAction.REPORT
        self.assertEqual(dict(rules.consistency.actions), want)

    def test_capitalization_exceptions_parse(self) -> None:
        text = 'schema = 1\n[capitalization]\nexceptions = ["AC/DC"]\n'
        rules = tr.parse_rules(text)
        self.assertEqual(rules.capitalization.exceptions, frozenset({"AC/DC"}))

    def test_invalid_sections_raise_config_error(self) -> None:
        for body in (
            '[consistency]\nnumbering = "fix"\n',
            '[consistency]\none_album_one_value = "fix"\n',
            '[consistency]\nrename_tracks = true\nfilenames = "ignore"\n',
            '[consistency]\nbogus = "fix"\n',
            '[capitalization]\nexceptions = [""]\n',
            "[capitalization]\nbogus = []\n",
        ):
            with self.subTest(body=body):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules("schema = 1\n" + body)

    def test_digest_changes_with_each_new_option(self) -> None:
        base = tr.parse_rules("schema = 1\n").digest
        variants = (
            "[consistency]\n",
            '[consistency]\nwhitespace = "ignore"\n',
            '[consistency]\ncapitalization = "fix"\n',
            "[consistency]\nrename_tracks = true\n",
            "[capitalization]\nexceptions = []\n",
            '[capitalization]\nexceptions = ["AC/DC"]\n',
            '[capitalization]\nexceptions = ["deadmau5"]\n',
        )
        digests = [tr.parse_rules("schema = 1\n" + body).digest for body in variants]
        # An empty exceptions list equals the omitted table, so it shares the base.
        self.assertEqual(digests[4], base)
        distinct = [base, *digests[:4], *digests[5:]]
        self.assertEqual(len(set(distinct)), len(distinct))

    def test_float_schema_is_rejected(self) -> None:
        with self.assertRaises(te.ConfigError):
            tr.parse_rules("schema = 1.0\n")


class ParseRulesFuzzTest(unittest.TestCase):
    """Hypothesis fuzz tests for `ts_rules.parse_rules`."""

    @given(st.text(max_size=256))
    def test_fuzz_parse_rules(self, text: str) -> None:
        try:
            rules = tr.parse_rules(text)
        except te.ConfigError:
            return
        self.assertEqual(rules.schema, 1)
        self.assertEqual(len(rules.digest), 64)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
