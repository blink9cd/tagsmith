"""Unit and Hypothesis property tests for `ts_health_rules` and its `ts_rules` wiring.

Covers `[health]` and `[genres]` defaults, valid parsing at boundary values, type and
bounds validation (including bool and non-finite rejection), duplicate canonical-genre
rejection, self-map and cycle rejection in `[genres.map]`, backward compatibility when
omitted from `rules.toml`, digest invariance, and Hypothesis fuzzing of both parsers.
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_health_rules",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_health_rules")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_errors as te  # noqa: E402 - import follows ts_located bootstrap
import ts_health_rules as hr  # noqa: E402 - import follows ts_located bootstrap
import ts_rules as tr  # noqa: E402 - import follows ts_located bootstrap


class HealthRulesParseTest(unittest.TestCase):
    """Validation and defaults for `[health]` in `rules.toml`."""

    def test_defaults_on_none_and_empty_table(self) -> None:
        expected = hr.HealthRules(
            gain_target_db=99.0,
            fake_320_min_kbps=256,
            fake_320_cutoff_hz=16500,
        )
        self.assertEqual(hr.HealthRules(), expected)
        self.assertEqual(hr.parse_health_rules(None), expected)
        self.assertEqual(hr.parse_health_rules({}), expected)

    def test_valid_values_and_boundaries(self) -> None:
        low = hr.parse_health_rules(
            {
                "gain_target_db": 75,
                "fake_320_min_kbps": 192,
                "fake_320_cutoff_hz": 12000,
            }
        )
        self.assertEqual(low.gain_target_db, 75.0)
        self.assertIsInstance(low.gain_target_db, float)
        self.assertEqual(low.fake_320_min_kbps, 192)
        self.assertEqual(low.fake_320_cutoff_hz, 12000)

        high = hr.parse_health_rules(
            {
                "gain_target_db": 105.0,
                "fake_320_min_kbps": 320,
                "fake_320_cutoff_hz": 20000,
            }
        )
        self.assertEqual(high.gain_target_db, 105.0)
        self.assertEqual(high.fake_320_min_kbps, 320)
        self.assertEqual(high.fake_320_cutoff_hz, 20000)

    def test_non_table_and_unknown_key_raise(self) -> None:
        for bad in ("bad", 1, [99.0]):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_health_rules(bad)
        with self.assertRaises(te.ConfigError):
            hr.parse_health_rules({"gain_target": 99.0})

    def test_invalid_gain_target_db_raises(self) -> None:
        for bad in (
            True,
            False,
            "99.0",
            74.9,
            105.1,
            math.nan,
            math.inf,
            -math.inf,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_health_rules({"gain_target_db": bad})

    def test_invalid_fake_320_min_kbps_raises(self) -> None:
        for bad in (True, False, 256.0, "256", 191, 321):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_health_rules({"fake_320_min_kbps": bad})

    def test_invalid_fake_320_cutoff_hz_raises(self) -> None:
        for bad in (True, False, 16500.0, "16500", 11999, 20001):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_health_rules({"fake_320_cutoff_hz": bad})


class GenreRulesParseTest(unittest.TestCase):
    """Validation, immutability, and cycle rejection for `[genres]`."""

    def test_defaults_on_none_and_empty_table(self) -> None:
        expected = hr.GenreRules()
        self.assertEqual(expected.canonical, ())
        self.assertEqual(dict(expected.mapping), {})
        self.assertEqual(hr.parse_genre_rules(None), expected)
        self.assertEqual(hr.parse_genre_rules({}), expected)

    def test_mapping_is_copied_and_read_only(self) -> None:
        source = {"Punk-Pop": "Pop Punk"}
        rules = hr.GenreRules(canonical=("Pop Punk",), mapping=source)
        source["Hip Hop"] = "Hip-Hop"
        self.assertEqual(dict(rules.mapping), {"Punk-Pop": "Pop Punk"})
        with self.assertRaises(TypeError):
            rules.mapping["Rock"] = "Alt Rock"  # type: ignore[index]

    def test_valid_canonical_and_acyclic_map(self) -> None:
        got = hr.parse_genre_rules(
            {
                "canonical": ["Rock", " Pop Punk "],
                "map": {
                    " Punk-Pop ": " Pop Punk ",
                    "Hip Hop": "Hip-Hop",
                    "Rap": "Hip Hop",
                },
            }
        )
        self.assertEqual(got.canonical, ("Rock", "Pop Punk"))
        self.assertEqual(
            dict(got.mapping),
            {
                "Punk-Pop": "Pop Punk",
                "Hip Hop": "Hip-Hop",
                "Rap": "Hip Hop",
            },
        )

    def test_non_table_and_unknown_key_raise(self) -> None:
        for bad in ("Rock", 1, ["Rock"]):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_genre_rules(bad)
        with self.assertRaises(te.ConfigError):
            hr.parse_genre_rules({"mapping": {"a": "b"}})

    def test_invalid_canonical_raises(self) -> None:
        for bad in (
            "Rock",
            [123],
            [""],
            ["   "],
            ["Rock", "Rock"],
            ["Rock", " Rock "],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_genre_rules({"canonical": bad})

    def test_invalid_map_types_and_empty_strings_raise(self) -> None:
        for bad in (
            ["a"],
            "a",
            {"": "Rock"},
            {"  ": "Rock"},
            {"Rock": ""},
            {"Rock": "  "},
            {"Rock": 123},
            {123: "Rock"},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(te.ConfigError):
                    hr.parse_genre_rules({"map": bad})

    def test_self_mapping_raises(self) -> None:
        for bad_map in ({"Rock": "Rock"}, {"Rock": " Rock "}, {" Rock ": "Rock"}):
            with self.subTest(bad_map=bad_map):
                with self.assertRaises(te.ConfigError):
                    hr.parse_genre_rules({"map": bad_map})

    def test_post_strip_key_collision_raises(self) -> None:
        with self.assertRaises(te.ConfigError):
            hr.parse_genre_rules({"map": {"Rock": "Alt Rock", " Rock ": "Indie Rock"}})

    def test_two_node_and_longer_cycles_raise(self) -> None:
        for bad_map in (
            {"A": "B", "B": "A"},
            {" A ": " B ", "B": "A"},
            {"A": "B", "B": "C", "C": "A"},
            {"X": "A", "A": "B", "B": "A"},
        ):
            with self.subTest(bad_map=bad_map):
                with self.assertRaises(te.ConfigError):
                    hr.parse_genre_rules({"map": bad_map})


class RulesWiringTest(unittest.TestCase):
    """`[health]` and `[genres]` wire cleanly into `ts_rules.Rules`."""

    def test_reexports_are_identical_objects(self) -> None:
        self.assertIs(tr.HealthRules, hr.HealthRules)
        self.assertIs(tr.GenreRules, hr.GenreRules)

    def test_default_rules_and_omitted_sections_use_defaults(self) -> None:
        for rules in (tr.default_rules(), tr.parse_rules("schema = 1\n")):
            self.assertEqual(rules.health, hr.HealthRules())
            self.assertEqual(rules.genres, hr.GenreRules())

    def test_parse_rules_populates_health_and_genres_without_changing_digest(
        self,
    ) -> None:
        base = tr.parse_rules('schema = 1\n[fields]\nremove = ["TENC"]\n')
        text = """
schema = 1

[fields]
remove = ["TENC"]

[health]
gain_target_db = 96.5
fake_320_min_kbps = 288
fake_320_cutoff_hz = 17000

[genres]
canonical = ["Rock", "Pop Punk"]

[genres.map]
"Punk-Pop" = "Pop Punk"
"Hip Hop" = "Hip-Hop"
"""
        rules = tr.parse_rules(text)
        self.assertEqual(rules.digest, base.digest)
        self.assertEqual(
            rules.health,
            hr.HealthRules(
                gain_target_db=96.5,
                fake_320_min_kbps=288,
                fake_320_cutoff_hz=17000,
            ),
        )
        self.assertEqual(rules.genres.canonical, ("Rock", "Pop Punk"))
        self.assertEqual(
            dict(rules.genres.mapping),
            {"Punk-Pop": "Pop Punk", "Hip Hop": "Hip-Hop"},
        )

    def test_invalid_health_or_genres_in_toml_raises_config_error(self) -> None:
        for body in (
            "[health]\ngain_target_db = 200.0\n",
            "[health]\nextra = 1\n",
            '[genres]\ncanonical = [""]\n',
            '[genres.map]\n"A" = "B"\n"B" = "A"\n',
        ):
            with self.subTest(body=body):
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules("schema = 1\n" + body)


#: TOML-like scalar values a section parser may meet.
_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=30000),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
)
#: Health section keys mixing valid keys with arbitrary strings.
_HEALTH_KEYS = st.one_of(
    st.sampled_from(["gain_target_db", "fake_320_min_kbps", "fake_320_cutoff_hz"]),
    st.text(max_size=12),
)
#: Genre section keys mixing valid keys with arbitrary strings.
_GENRE_KEYS = st.one_of(
    st.sampled_from(["canonical", "map"]),
    st.text(max_size=12),
)
#: Arbitrary `[health]` inputs.
_HEALTH_SECTIONS = st.one_of(
    _SCALARS,
    st.lists(_SCALARS, max_size=4),
    st.dictionaries(_HEALTH_KEYS, _SCALARS, max_size=4),
)
#: Arbitrary `[genres]` inputs.
_GENRE_SECTIONS = st.one_of(
    _SCALARS,
    st.lists(_SCALARS, max_size=4),
    st.dictionaries(
        _GENRE_KEYS,
        st.one_of(
            _SCALARS,
            st.lists(_SCALARS, max_size=4),
            st.dictionaries(st.text(max_size=6), _SCALARS, max_size=4),
        ),
        max_size=4,
    ),
)


class HealthGenreFuzzTest(unittest.TestCase):
    """Hypothesis fuzz tests: parsers raise only `ConfigError` and enforce invariants."""

    @given(_HEALTH_SECTIONS)
    def test_fuzz_parse_health_rules(self, raw: object) -> None:
        try:
            rules = hr.parse_health_rules(raw)
        except te.ConfigError:
            return
        self.assertGreaterEqual(rules.gain_target_db, hr.MIN_GAIN_TARGET_DB)
        self.assertLessEqual(rules.gain_target_db, hr.MAX_GAIN_TARGET_DB)
        self.assertGreaterEqual(rules.fake_320_min_kbps, hr.MIN_FAKE_320_MIN_KBPS)
        self.assertLessEqual(rules.fake_320_min_kbps, hr.MAX_FAKE_320_MIN_KBPS)
        self.assertGreaterEqual(rules.fake_320_cutoff_hz, hr.MIN_FAKE_320_CUTOFF_HZ)
        self.assertLessEqual(rules.fake_320_cutoff_hz, hr.MAX_FAKE_320_CUTOFF_HZ)

    @given(_GENRE_SECTIONS)
    def test_fuzz_parse_genre_rules(self, raw: object) -> None:
        try:
            rules = hr.parse_genre_rules(raw)
        except te.ConfigError:
            return
        self.assertEqual(len(set(rules.canonical)), len(rules.canonical))
        for item in rules.canonical:
            self.assertTrue(item and item == item.strip())
        for src, dst in rules.mapping.items():
            self.assertTrue(src and src == src.strip())
            self.assertTrue(dst and dst == dst.strip())
            self.assertNotEqual(src, dst)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
