"""Unit and Hypothesis property tests for `ts_text_checks`.

Covers whitespace trimming and collapsing, every featuring-credit form `strip_featuring`
removes and the parentheticals it must keep, its undecidable cases and idempotence, sort
frame sync with and without leading-article inversion, English title case (minor words,
colon and dash boundaries, acronyms, exceptions), and how `check_track_text` orders,
composes and filters findings by each check's action.
"""

from __future__ import annotations

import sys
import unittest
from collections.abc import Mapping
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_text_checks",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_text_checks")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_text_checks as tc  # noqa: E402 - import follows ts_located bootstrap

Check = cr.ConsistencyCheck
Action = cr.CheckAction


def _rules(**overrides: cr.CheckAction) -> cr.ConsistencyRules:
    """Return rules where every check reports, except the named overrides."""
    actions = {check: Action.REPORT for check in Check}
    for name, action in overrides.items():
        actions[Check(name)] = action
    return cr.ConsistencyRules(actions=actions)


def _run(
    frames: Mapping[str, str],
    rules: cr.ConsistencyRules | None = None,
    exceptions: frozenset[str] = frozenset(),
) -> tuple[tc.TextCheckFinding, ...]:
    """Run `check_track_text` with report-everything rules by default."""
    return tc.check_track_text(
        frames,
        rules if rules is not None else _rules(),
        cr.CapitalizationRules(exceptions=exceptions),
    )


class NormalizeWhitespaceTest(unittest.TestCase):
    """`normalize_whitespace` trims the ends and collapses space runs."""

    def test_trims_and_collapses(self) -> None:
        self.assertEqual(tc.normalize_whitespace("  A   B  C \t"), "A B C")

    def test_clean_text_is_unchanged(self) -> None:
        self.assertEqual(tc.normalize_whitespace("A B"), "A B")


class StripFeaturingTest(unittest.TestCase):
    """`strip_featuring` removes featuring credits and keeps everything else."""

    def test_strips_parenthesized_and_bracketed_forms(self) -> None:
        cases = {
            "Song (feat. X)": "Song",
            "Song (Feat X)": "Song",
            "Song (ft. X & Y)": "Song",
            "Song (FT X)": "Song",
            "Song (featuring X)": "Song",
            "Song [feat. X]": "Song",
            "Song [ft. X]": "Song",
            "Song(feat. X)": "Song",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), expected)

    def test_strips_bare_trailing_forms(self) -> None:
        cases = {
            "Song feat. X": "Song",
            "Song Ft. X and Y": "Song",
            "Song featuring X": "Song",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), expected)

    def test_keeps_non_featuring_parentheticals(self) -> None:
        for title in ("Song (Live)", "Song (Acoustic)", "Song (Remix)", "Song [Demo]"):
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), title)

    def test_keeps_other_parentheticals_around_a_stripped_credit(self) -> None:
        self.assertEqual(tc.strip_featuring("Song (feat. X) (Live)"), "Song (Live)")

    def test_strips_feat_clause_inside_mixed_parenthetical(self) -> None:
        self.assertEqual(tc.strip_featuring("Song (X Remix feat. Y)"), "Song (X Remix)")

    def test_reaches_a_fixpoint_across_both_forms(self) -> None:
        self.assertEqual(tc.strip_featuring("Song feat. A (feat. B)"), "Song")

    def test_leaves_words_that_merely_contain_the_tokens(self) -> None:
        for title in ("A Feat of Strength", "Left Behind", "Heroic Feat", "Soft. X"):
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), title)

    def test_leaves_non_credit_ft_groups_unchanged(self) -> None:
        for title in (
            "Song (Live at Ft. Worth)",
            "Song (Ft Lauderdale Mix)",
            "Song (Live in Ft. Worth feat. X)",
        ):
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), title)

    def test_strips_mixed_clause_after_each_version_marker(self) -> None:
        for marker in sorted(tc.VERSION_MARKERS):
            with self.subTest(marker=marker):
                self.assertEqual(
                    tc.strip_featuring(f"Song (X {marker} ft. Y)"), f"Song (X {marker})"
                )

    def test_drops_a_dangling_separator_before_a_bare_credit(self) -> None:
        for separator in ("-", "\u2013", "\u2014"):
            with self.subTest(separator=separator):
                title = f"Song {separator} feat. X"
                self.assertEqual(tc.strip_featuring(title), "Song")

    def test_strips_mixed_clause_after_acoustic(self) -> None:
        self.assertEqual(
            tc.strip_featuring("Song (Acoustic feat. Y)"), "Song (Acoustic)"
        )

    def test_keeps_a_leading_credit_group_ending_in_a_marker(self) -> None:
        self.assertEqual(
            tc.strip_featuring("Song (feat. DJ Mix)"), "Song (feat. DJ Mix)"
        )

    def test_keeps_a_bare_credit_after_only_a_separator(self) -> None:
        for title in (" - feat. X", "- feat. X", " \u2013 ft. X"):
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), title)

    def test_strips_a_bare_trailing_ft_place_name_per_r9(self) -> None:
        self.assertEqual(tc.strip_featuring("Live in Ft. Lauderdale"), "Live in")

    def test_leaves_undecidable_titles_unchanged(self) -> None:
        for title in (
            "(feat. X) Song",
            "feat. X",
            "Song ((feat. X))",
            "Song (feat. X",
            "Song (feat. X]",
            "Song feat. X)",
            "Song feat. X (Live)",
            "Song (feat.)",
            "",
        ):
            with self.subTest(title=title):
                self.assertEqual(tc.strip_featuring(title), title)

    def test_is_idempotent_on_examples(self) -> None:
        for title in ("Song (feat. X)", "Song (X Remix feat. Y)", "Song feat. X"):
            with self.subTest(title=title):
                once = tc.strip_featuring(title)
                self.assertEqual(tc.strip_featuring(once), once)


class ExpectedSortValueTest(unittest.TestCase):
    """`expected_sort_value` keeps inversion style when the existing frame used it."""

    def test_preserves_inversion_for_each_article(self) -> None:
        cases = {
            "The Strokes": "Strokes, The",
            "A Tribe": "Tribe, A",
            "An Album": "Album, An",
        }
        for display, expected in cases.items():
            with self.subTest(display=display):
                self.assertEqual(
                    tc.expected_sort_value(display, "Stale, The"), expected
                )

    def test_syncs_to_display_without_inversion_style(self) -> None:
        self.assertEqual(
            tc.expected_sort_value("The Strokes", "Strokes"), "The Strokes"
        )

    def test_article_style_never_becomes_person_style(self) -> None:
        cases = {
            ("Black Keys", "Old, The"): "Black Keys",
            ("Abbey Road", "Album, The"): "Abbey Road",
            ("Jane Doe Smith", "Old, John"): "Jane Doe Smith",
        }
        for (display, existing), expected in cases.items():
            with self.subTest(display=display, existing=existing):
                self.assertEqual(tc.expected_sort_value(display, existing), expected)

    def test_syncs_to_display_without_an_article(self) -> None:
        self.assertEqual(tc.expected_sort_value("Strokes", "Old, The"), "Strokes")


class TitleCaseTest(unittest.TestCase):
    """`to_title_case` applies English title case with its documented exceptions."""

    def test_capitalizes_words_and_lowercases_minor_words(self) -> None:
        self.assertEqual(
            tc.to_title_case("the sound Of the city and a song"),
            "The Sound of the City and a Song",
        )

    def test_capitalizes_last_word_even_when_minor(self) -> None:
        self.assertEqual(tc.to_title_case("what you came for"), "What You Came For")

    def test_capitalizes_after_colon_and_dash(self) -> None:
        self.assertEqual(tc.to_title_case("part one: the end"), "Part One: The End")
        self.assertEqual(tc.to_title_case("song - a remix"), "Song - A Remix")
        self.assertEqual(
            tc.to_title_case("song \u2013 the edit"), "Song \u2013 The Edit"
        )

    def test_preserves_acronyms_and_mixed_case(self) -> None:
        self.assertEqual(
            tc.to_title_case("live in the USA with DJ iPhone"),
            "Live in the USA With DJ iPhone",
        )

    def test_all_caps_minor_word_is_kept_as_an_acronym(self) -> None:
        self.assertEqual(tc.to_title_case("songs OF love"), "Songs OF Love")

    def test_leaves_words_not_starting_with_a_letter(self) -> None:
        self.assertEqual(
            tc.to_title_case("2nd song (live) 'til ..."), "2nd Song (Live) 'Til ..."
        )

    def test_honors_exceptions_case_insensitively(self) -> None:
        exceptions = frozenset({"Andrew W.K.", "vol. ii", "deadmau5"})
        self.assertEqual(
            tc.to_title_case("party hard by andrew w.k., vol. ii", exceptions),
            "Party Hard by andrew w.k., vol. ii",
        )
        self.assertEqual(tc.to_title_case("deadmau5 live", exceptions), "deadmau5 Live")

    def test_keeps_initials_numerals_and_acronyms_without_exceptions(self) -> None:
        for text in ("Andrew W.K.", "Vol. II", "AC/DC"):
            with self.subTest(text=text):
                self.assertEqual(tc.to_title_case(text), text)

    def test_title_case_text_is_unchanged(self) -> None:
        self.assertEqual(tc.to_title_case("Song of the Year"), "Song of the Year")
        self.assertEqual(tc.to_title_case(""), "")


class CheckTrackTextTest(unittest.TestCase):
    """`check_track_text` orders, composes and filters findings by action."""

    def test_clean_frames_yield_no_findings(self) -> None:
        frames = {"TIT2": "Song of the Year", "TPE1": "The Band", "TSOP": "Band, The"}
        self.assertEqual(_run(frames), ())

    def test_whitespace_covers_every_text_frame(self) -> None:
        keys = ("TIT2", "TPE1", "TPE2", "TALB", "TCON", "TSOA", "TSOP", "TSO2", "TSOT")
        frames = {key: " Value " for key in keys}
        frames["XXXX"] = " other "
        findings = _run(frames, _rules(sort_fields=Action.IGNORE))
        self.assertEqual([f.frame_key for f in findings], list(keys))
        self.assertTrue(all(f.check is Check.WHITESPACE for f in findings))
        self.assertEqual(findings[0].before, " Value ")
        self.assertEqual(findings[0].after, "Value")
        self.assertEqual(findings[0].action, Action.REPORT)
        self.assertIn("TIT2", findings[0].message)

    def test_featuring_applies_to_title_only(self) -> None:
        frames = {"TIT2": "Song (feat. X)", "TALB": "Album (feat. X)"}
        findings = _run(frames, _rules(capitalization=Action.IGNORE))
        self.assertEqual(
            [(f.check, f.frame_key, f.after) for f in findings],
            [(Check.FEATURING, "TIT2", "Song")],
        )

    def test_sort_fields_pairs_and_never_invents(self) -> None:
        frames = {
            "TALB": "The Album",
            "TSOA": "Old, The",
            "TPE1": "Artist",
            "TSOP": "Other",
            "TPE2": "Band",
            "TIT2": "Song",
            "TSOT": "Song",
        }
        findings = _run(frames)
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings],
            [("TSOA", "Album, The"), ("TSOP", "Artist")],
        )
        self.assertTrue(all(f.check is Check.SORT_FIELDS for f in findings))

    def test_sort_fields_accepts_display_or_inversion(self) -> None:
        for sort in ("The Album", "Album, The"):
            with self.subTest(sort=sort):
                self.assertEqual(_run({"TALB": "The Album", "TSOA": sort}), ())

    def test_sort_fields_accept_person_name_inversion(self) -> None:
        self.assertEqual(_run({"TPE1": "John Smith", "TSOP": "Smith, John"}), ())
        self.assertEqual(_run({"TPE2": "John Smith", "TSO2": "Smith, John"}), ())

    def test_sort_fields_flag_person_style_on_album_and_title(self) -> None:
        frames = {
            "TALB": "Greatest Hits",
            "TSOA": "Hits, Greatest",
            "TIT2": "Big Song",
            "TSOT": "Song, Big",
        }
        findings = _run(frames)
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings],
            [("TSOA", "Greatest Hits"), ("TSOT", "Big Song")],
        )

    def test_sort_fields_prefer_article_style_over_person_style(self) -> None:
        findings = _run({"TPE1": "Black Keys", "TSOP": "Old, The"})
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings], [("TSOP", "Black Keys")]
        )
        findings = _run({"TPE2": "The Black Keys", "TSO2": "Old, The"})
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings], [("TSO2", "Black Keys, The")]
        )

    def test_sort_fields_keep_person_style_for_a_longer_name(self) -> None:
        findings = _run({"TPE1": "Jane Doe Smith", "TSOP": "Old, John"})
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings], [("TSOP", "Smith, Jane Doe")]
        )

    def test_sort_fields_keep_person_name_style_on_change(self) -> None:
        findings = _run({"TPE1": "Jane Doe", "TSOP": "Smith, John"})
        self.assertEqual(
            [(f.frame_key, f.after) for f in findings], [("TSOP", "Doe, Jane")]
        )

    def test_sort_fields_never_copy_a_reported_whitespace_defect(self) -> None:
        rules = _rules(sort_fields=Action.FIX)
        findings = _run({"TIT2": "Song ", "TSOT": "Song"}, rules)
        self.assertEqual(
            [(f.check, f.frame_key) for f in findings], [(Check.WHITESPACE, "TIT2")]
        )
        findings = _run({"TIT2": "New  Song ", "TSOT": "Song"}, rules)
        self.assertEqual(findings[-1].after, "New Song")

    def test_sort_fields_skip_a_blank_display(self) -> None:
        self.assertEqual(
            _run({"TALB": "", "TSOA": "X"}, _rules(whitespace=Action.IGNORE)), ()
        )

    def test_capitalization_applies_to_title_and_album(self) -> None:
        frames = {"TIT2": "a song", "TALB": "an album", "TPE1": "an artist"}
        findings = _run(frames)
        self.assertEqual(
            [(f.check, f.frame_key, f.after) for f in findings],
            [
                (Check.CAPITALIZATION, "TIT2", "A Song"),
                (Check.CAPITALIZATION, "TALB", "An Album"),
            ],
        )

    def test_capitalization_honors_exceptions(self) -> None:
        self.assertEqual(
            _run({"TIT2": "deadmau5"}, exceptions=frozenset({"DEADMAU5"})), ()
        )

    def test_ignore_emits_nothing(self) -> None:
        rules = _rules(**{check.value: Action.IGNORE for check in Check})
        frames = {"TIT2": " a song (feat. X) ", "TALB": "x", "TSOA": "y"}
        self.assertEqual(_run(frames, rules), ())

    def test_fix_findings_compose_in_order(self) -> None:
        rules = _rules(
            whitespace=Action.FIX,
            featuring=Action.FIX,
            sort_fields=Action.FIX,
            capitalization=Action.FIX,
        )
        frames = {"TIT2": " a  song (feat. X) ", "TSOT": "a song"}
        findings = _run(frames, rules)
        self.assertEqual(
            [(f.check, f.frame_key, f.before, f.after) for f in findings],
            [
                (Check.WHITESPACE, "TIT2", " a  song (feat. X) ", "a song (feat. X)"),
                (Check.FEATURING, "TIT2", "a song (feat. X)", "a song"),
                (Check.CAPITALIZATION, "TIT2", "a song", "A Song"),
                (Check.SORT_FIELDS, "TSOT", "a song", "A Song"),
            ],
        )
        self.assertTrue(all(f.action is Action.FIX for f in findings))

    def test_a_second_run_on_fixed_output_proposes_no_fix(self) -> None:
        rules = _rules(**{check.value: Action.FIX for check in tc.TEXT_CHECKS})
        frames = {
            "TIT2": " a  song (feat. X) ",
            "TSOT": "a song",
            "TALB": "the  album",
            "TSOA": "album,  the",
            "TPE1": "jane doe",
            "TSOP": "Doe, Jane",
            "TPE2": "Band",
            "TSO2": "Other",
        }
        fixed = dict(frames)
        for finding in _run(frames, rules):
            if finding.action is Action.FIX:
                fixed[finding.frame_key] = finding.after
        self.assertEqual(fixed["TSOT"], "A Song")
        self.assertEqual(fixed["TSOA"], "Album, The")
        self.assertEqual(fixed["TSOP"], "doe, jane")
        self.assertEqual(fixed["TSO2"], "Other")
        second = _run(fixed, rules)
        self.assertFalse([f for f in second if f.action is Action.FIX])

    def test_report_findings_do_not_feed_later_checks(self) -> None:
        rules = _rules(featuring=Action.FIX)
        findings = _run({"TIT2": " Song (feat. X)"}, rules)
        self.assertEqual(
            [(f.check, f.action, f.before, f.after) for f in findings],
            [
                (Check.WHITESPACE, Action.REPORT, " Song (feat. X)", "Song (feat. X)"),
                (Check.FEATURING, Action.FIX, " Song (feat. X)", " Song"),
            ],
        )

    def test_finding_is_frozen(self) -> None:
        finding = _run({"TIT2": " Song"})[0]
        with self.assertRaises(AttributeError):
            # mypy rejects assigning to a frozen dataclass field; that error is the point.
            finding.after = "x"  # type: ignore[misc]


#: Fragments that steer the fuzz toward brackets, credit tokens and separators.
_TITLE_TOKENS = st.sampled_from(
    ["(", ")", "[", "]", " feat. ", " ft ", "featuring ", " Remix", " - ", " "]
)
#: Titles mixing arbitrary text with the tokens `strip_featuring` reacts to.
_TITLES = st.one_of(
    st.text(max_size=128),
    st.lists(st.one_of(st.text(max_size=12), _TITLE_TOKENS), max_size=16).map("".join),
)


class StripFeaturingFuzzTest(unittest.TestCase):
    """Hypothesis fuzz test: `strip_featuring` never crashes and is idempotent."""

    @given(_TITLES)
    def test_fuzz_strip_featuring(self, title: str) -> None:
        once = tc.strip_featuring(title)
        self.assertIsInstance(once, str)
        self.assertLessEqual(len(once), len(title))
        self.assertEqual(tc.strip_featuring(once), once)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
