"""Unit and Hypothesis property tests for `ts_consistency_rules`.

Covers the report-only defaults used when `[consistency]` is omitted, the configured
defaults used when it is present, per-check overrides, the report-only guard on
`numbering` and `one_album_one_value`, the `rename_tracks` guard and its promotion of
`filenames` to `fix`, `[capitalization].exceptions` validation, unknown-key rejection,
the frozen value types, and fuzzing of both section parsers.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_consistency_rules",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_consistency_rules")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_errors as te  # noqa: E402 - import follows ts_located bootstrap

Check = cr.ConsistencyCheck
Action = cr.CheckAction

#: Checks whose configured default is `report` rather than `fix`.
_CONFIGURED_REPORT: frozenset[cr.ConsistencyCheck] = frozenset(
    {Check.NUMBERING, Check.ONE_ALBUM_ONE_VALUE, Check.FILENAMES, Check.CAPITALIZATION}
)


class VocabularyTest(unittest.TestCase):
    """Enum values and the report-only check set match the `rules.toml` schema."""

    def test_check_action_values(self) -> None:
        self.assertEqual([a.value for a in Action], ["fix", "report", "ignore"])

    def test_consistency_check_values_are_the_toml_keys(self) -> None:
        self.assertEqual(
            [c.value for c in Check],
            [
                "whitespace",
                "featuring",
                "artist_album_artist",
                "track_numbers",
                "disc_numbers",
                "numbering",
                "one_album_one_value",
                "compilation",
                "sort_fields",
                "filenames",
                "tag_versions",
                "capitalization",
            ],
        )

    def test_report_only_checks(self) -> None:
        self.assertEqual(
            cr.REPORT_ONLY_CHECKS,
            frozenset({Check.NUMBERING, Check.ONE_ALBUM_ONE_VALUE}),
        )


class DefaultsTest(unittest.TestCase):
    """Report-only defaults when omitted and configured defaults when present."""

    def test_default_consistency_rules_are_report_only(self) -> None:
        rules = cr.default_consistency_rules()
        self.assertEqual(dict(rules.actions), {c: Action.REPORT for c in Check})
        self.assertFalse(rules.rename_tracks)

    def test_configured_defaults(self) -> None:
        got = cr.configured_consistency_defaults()
        for check in Check:
            with self.subTest(check=check):
                want = Action.REPORT if check in _CONFIGURED_REPORT else Action.FIX
                self.assertEqual(got[check], want)

    def test_configured_defaults_are_read_only(self) -> None:
        got = cr.configured_consistency_defaults()
        with self.assertRaises(TypeError):
            got[Check.WHITESPACE] = Action.IGNORE  # type: ignore[index]

    def test_none_section_gives_report_only_defaults(self) -> None:
        self.assertEqual(
            cr.parse_consistency_section(None), cr.default_consistency_rules()
        )

    def test_empty_section_gives_configured_defaults(self) -> None:
        rules = cr.parse_consistency_section({})
        self.assertEqual(
            dict(rules.actions), dict(cr.configured_consistency_defaults())
        )
        self.assertFalse(rules.rename_tracks)


class ConsistencyParseTest(unittest.TestCase):
    """Per-check overrides and validation of `[consistency]`."""

    def test_override_each_check(self) -> None:
        rules = cr.parse_consistency_section(
            {"whitespace": "ignore", "capitalization": "fix", "numbering": "ignore"}
        )
        self.assertEqual(rules.actions[Check.WHITESPACE], Action.IGNORE)
        self.assertEqual(rules.actions[Check.CAPITALIZATION], Action.FIX)
        self.assertEqual(rules.actions[Check.NUMBERING], Action.IGNORE)
        self.assertEqual(rules.actions[Check.FEATURING], Action.FIX)

    def test_fix_on_report_only_checks_raises(self) -> None:
        for key in ("numbering", "one_album_one_value"):
            with self.subTest(key=key):
                with self.assertRaises(te.ConfigError):
                    cr.parse_consistency_section({key: "fix"})

    def test_report_only_checks_accept_report_and_ignore(self) -> None:
        for key in ("numbering", "one_album_one_value"):
            for value in ("report", "ignore"):
                with self.subTest(key=key, value=value):
                    rules = cr.parse_consistency_section({key: value})
                    self.assertEqual(rules.actions[Check(key)], Action(value))

    def test_non_table_raises(self) -> None:
        for bad in ("fix", 1, ["fix"]):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    cr.parse_consistency_section(bad)

    def test_unknown_key_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_consistency_section({"whitespaces": "fix"})

    def test_non_string_action_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_consistency_section({"whitespace": True})

    def test_invalid_action_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_consistency_section({"whitespace": "repair"})

    def test_non_bool_rename_tracks_raises(self) -> None:
        for bad in (1, "true", 0):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    cr.parse_consistency_section({"rename_tracks": bad})


class RenameTracksTest(unittest.TestCase):
    """The `rename_tracks` opt-in guard and its interaction with `filenames`."""

    def test_rename_tracks_with_filenames_fix(self) -> None:
        rules = cr.parse_consistency_section(
            {"rename_tracks": True, "filenames": "fix"}
        )
        self.assertTrue(rules.rename_tracks)
        self.assertEqual(rules.actions[Check.FILENAMES], Action.FIX)

    def test_rename_tracks_promotes_report_to_fix(self) -> None:
        for section in (
            {"rename_tracks": True, "filenames": "report"},
            {"rename_tracks": True},
        ):
            with self.subTest(section=section):
                rules = cr.parse_consistency_section(section)
                self.assertTrue(rules.rename_tracks)
                self.assertEqual(rules.actions[Check.FILENAMES], Action.FIX)

    def test_rename_tracks_with_filenames_ignore_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_consistency_section({"rename_tracks": True, "filenames": "ignore"})

    def test_rename_tracks_false_leaves_filenames_alone(self) -> None:
        rules = cr.parse_consistency_section({"rename_tracks": False})
        self.assertFalse(rules.rename_tracks)
        self.assertEqual(rules.actions[Check.FILENAMES], Action.REPORT)


class CapitalizationParseTest(unittest.TestCase):
    """Validation of `[capitalization].exceptions`."""

    def test_none_section_gives_empty_exceptions(self) -> None:
        self.assertEqual(
            cr.parse_capitalization_section(None), cr.CapitalizationRules()
        )
        self.assertEqual(cr.CapitalizationRules().exceptions, frozenset())

    def test_empty_table_gives_empty_exceptions(self) -> None:
        got = cr.parse_capitalization_section({})
        self.assertEqual(got.exceptions, frozenset())

    def test_exceptions_parse_verbatim(self) -> None:
        names = ["Andrew W.K.", "Vol. II", "AC/DC", "deadmau5"]
        got = cr.parse_capitalization_section({"exceptions": names})
        self.assertEqual(got.exceptions, frozenset(names))

    def test_non_table_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_capitalization_section(["AC/DC"])

    def test_unknown_key_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            cr.parse_capitalization_section({"exception": ["AC/DC"]})

    def test_bad_exceptions_raise(self) -> None:
        for bad in ("AC/DC", ["AC/DC", 3], [""], ["  "], [["AC/DC"]]):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    cr.parse_capitalization_section({"exceptions": bad})


class ValueTypesTest(unittest.TestCase):
    """`ConsistencyRules` validates completeness and freezes its mapping."""

    def test_actions_mapping_is_read_only(self) -> None:
        rules = cr.default_consistency_rules()
        with self.assertRaises(TypeError):
            rules.actions[Check.WHITESPACE] = Action.FIX  # type: ignore[index]

    def test_constructor_copies_its_input(self) -> None:
        source = {c: Action.REPORT for c in Check}
        rules = cr.ConsistencyRules(actions=source)
        source[Check.WHITESPACE] = Action.FIX
        self.assertEqual(rules.actions[Check.WHITESPACE], Action.REPORT)

    def test_missing_check_raises_value_error(self) -> None:
        partial: dict[cr.ConsistencyCheck, cr.CheckAction] = {
            c: Action.REPORT for c in Check if c is not Check.FILENAMES
        }
        with self.assertRaises(ValueError):
            cr.ConsistencyRules(actions=partial)


#: TOML-like scalar values a section parser may meet.
_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.text(max_size=12),
    st.sampled_from(["fix", "report", "ignore"]),
)
#: Keys mixing the real schema keys with arbitrary text.
_KEYS = st.one_of(
    st.sampled_from([c.value for c in Check] + ["rename_tracks", "exceptions"]),
    st.text(max_size=12),
)
#: Well-formed `[consistency]` tables, so the fuzz also reaches the accepting paths.
_VALID_CONSISTENCY = st.fixed_dictionaries(
    {},
    optional={
        "rename_tracks": st.booleans(),
        "filenames": st.sampled_from(["fix", "report", "ignore"]),
        "numbering": st.sampled_from(["fix", "report", "ignore"]),
    },
)
#: Arbitrary section values: scalars, lists of scalars, or flat tables.
_SECTIONS = st.one_of(
    _VALID_CONSISTENCY,
    _SCALARS,
    st.lists(_SCALARS, max_size=4),
    st.dictionaries(_KEYS, st.one_of(_SCALARS, st.lists(_SCALARS, max_size=4))),
)


class SectionFuzzTest(unittest.TestCase):
    """Hypothesis fuzz tests: the parsers raise only `ConfigError` and stay consistent."""

    @given(_SECTIONS)
    def test_fuzz_parse_consistency_section(self, raw: object) -> None:
        try:
            rules = cr.parse_consistency_section(raw)
        except te.ConfigError:
            return
        self.assertEqual(set(rules.actions), set(Check))
        for check in cr.REPORT_ONLY_CHECKS:
            self.assertNotEqual(rules.actions[check], Action.FIX)
        if rules.rename_tracks:
            self.assertEqual(rules.actions[Check.FILENAMES], Action.FIX)

    @given(_SECTIONS)
    def test_fuzz_parse_capitalization_section(self, raw: object) -> None:
        try:
            rules = cr.parse_capitalization_section(raw)
        except te.ConfigError:
            return
        self.assertTrue(all(isinstance(item, str) for item in rules.exceptions))
        self.assertTrue(all(item.strip() for item in rules.exceptions))


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
