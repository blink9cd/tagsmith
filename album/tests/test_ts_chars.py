"""Unit and Hypothesis property tests for `ts_chars` character classification and folding.

Exercises all five character kinds (`compatibility`, `curly-quotes`, `dashes-ellipsis`,
`invisible`, `accents`), all three presets (`keys-only`, `keys-and-accents`,
`mac-keyboard`), per-kind `fix`/`report`/`ignore` overrides, `keep_values` exemption,
`unmappable` reporting, idempotence, and never-crash fuzzing of `classify_and_fold`.
"""

from __future__ import annotations

import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_char_types as ct  # noqa: E402 - import follows src bootstrap
import ts_chars as tc  # noqa: E402 - import follows src bootstrap

#: Deterministic Hypothesis profile satisfying `fuzz_gate` (no wall-clock deadline).
_PROFILE = "deterministic"
settings.register_profile(
    _PROFILE,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
    max_examples=200,
)
settings.load_profile(_PROFILE)


class PresetRulesTest(unittest.TestCase):
    """Built-in preset tables and `rules_for_preset` override handling."""

    def test_keys_only_preset_fixes_all_five_kinds(self) -> None:
        rules = tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)
        self.assertEqual(rules.preset, ct.CharPreset.KEYS_ONLY)
        for kind in ct.CharKind:
            self.assertEqual(rules.actions[kind], ct.CharAction.FIX)
        self.assertEqual(rules.keep_values, frozenset())

    def test_keys_and_accents_preset_ignores_only_accents(self) -> None:
        rules = tc.rules_for_preset(ct.CharPreset.KEYS_AND_ACCENTS)
        self.assertEqual(rules.actions[ct.CharKind.COMPATIBILITY], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.CURLY_QUOTES], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.DASHES_ELLIPSIS], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.INVISIBLE], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.ACCENTS], ct.CharAction.IGNORE)

    def test_mac_keyboard_preset_ignores_quotes_dashes_and_accents(self) -> None:
        rules = tc.rules_for_preset(ct.CharPreset.MAC_KEYBOARD)
        self.assertEqual(rules.actions[ct.CharKind.COMPATIBILITY], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.CURLY_QUOTES], ct.CharAction.IGNORE)
        self.assertEqual(
            rules.actions[ct.CharKind.DASHES_ELLIPSIS], ct.CharAction.IGNORE
        )
        self.assertEqual(rules.actions[ct.CharKind.INVISIBLE], ct.CharAction.FIX)
        self.assertEqual(rules.actions[ct.CharKind.ACCENTS], ct.CharAction.IGNORE)

    def test_rules_for_preset_applies_overrides_and_keep_values(self) -> None:
        rules = tc.rules_for_preset(
            ct.CharPreset.KEYS_ONLY,
            overrides={ct.CharKind.ACCENTS: ct.CharAction.REPORT},
            keep_values=frozenset({"Café"}),
        )
        self.assertEqual(rules.actions[ct.CharKind.ACCENTS], ct.CharAction.REPORT)
        self.assertEqual(rules.actions[ct.CharKind.COMPATIBILITY], ct.CharAction.FIX)
        self.assertEqual(rules.keep_values, frozenset({"Café"}))


class CharacterKindFoldingTest(unittest.TestCase):
    """Each of the five character kinds folds deterministically under `keys-only`."""

    def setUp(self) -> None:
        self.keys_only = tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)

    def test_plain_ascii_is_unchanged_with_no_hits(self) -> None:
        folded, hits = tc.classify_and_fold("Hello, World! 123\t\n", self.keys_only)
        self.assertEqual(folded, "Hello, World! 123\t\n")
        self.assertEqual(hits, ())

    def test_compatibility_characters_fold_via_nfkc(self) -> None:
        text = "H\u2082O \ufb01le \uff21\uff22 x\u00b2"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "H2O file AB x2")
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.COMPATIBILITY, "\u2082", "2", 1),
                tc.CharHit(ct.CharKind.COMPATIBILITY, "\ufb01", "fi", 1),
                tc.CharHit(ct.CharKind.COMPATIBILITY, "\uff21", "A", 1),
                tc.CharHit(ct.CharKind.COMPATIBILITY, "\uff22", "B", 1),
                tc.CharHit(ct.CharKind.COMPATIBILITY, "\u00b2", "2", 1),
            ),
        )

    def test_curly_quotes_fold_to_straight_ascii_quotes(self) -> None:
        text = "\u2018a\u2019 \u201ab\u201b \u201cc\u201d \u201ed\u201f"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "'a' 'b' \"c\" \"d\"")
        self.assertEqual(len(hits), 8)
        self.assertTrue(all(h.kind is ct.CharKind.CURLY_QUOTES for h in hits))
        self.assertEqual(
            [h.after for h in hits], ["'", "'", "'", "'", '"', '"', '"', '"']
        )

    def test_dashes_and_ellipsis_fold_to_hyphen_and_three_dots(self) -> None:
        text = "a\u2010b\u2011c\u2013d\u2014e\u2015f\u2026g"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "a-b-c-d-e-f...g")
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2010", "-", 1),
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2011", "-", 1),
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2013", "-", 1),
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2014", "-", 1),
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2015", "-", 1),
                tc.CharHit(ct.CharKind.DASHES_ELLIPSIS, "\u2026", "...", 1),
            ),
        )

    def test_invisible_characters_are_removed_or_converted_to_space(self) -> None:
        text = "a\u200bb\u200cc\u200dd\ufeffe\u00adf\u00a0g\u202fh"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "abcdef g h")
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.INVISIBLE, "\u200b", "", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\u200c", "", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\u200d", "", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\ufeff", "", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\u00ad", "", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\u00a0", " ", 1),
                tc.CharHit(ct.CharKind.INVISIBLE, "\u202f", " ", 1),
            ),
        )

    def test_precomposed_and_combining_latin_accents_fold_to_base_letters(self) -> None:
        text = "Caf\u00e9 \u00fcber na\u00efve e\u0301 u\u0308 \u1ec7 \u00e9\u0308"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "Cafe uber naive e u e e")
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.ACCENTS, "\u00e9", "e", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "\u00fc", "u", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "\u00ef", "i", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "e\u0301", "e", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "u\u0308", "u", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "\u1ec7", "e", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "\u00e9\u0308", "e", 1),
            ),
        )

    def test_repeated_hits_aggregate_counts_in_first_seen_order(self) -> None:
        text = "\u2018hi\u2019 \u2018bye\u2019 \U0001f3b5\U0001f3b5"
        folded, hits = tc.classify_and_fold(text, self.keys_only)
        self.assertEqual(folded, "'hi' 'bye' \U0001f3b5\U0001f3b5")
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.CURLY_QUOTES, "\u2018", "'", 2),
                tc.CharHit(ct.CharKind.CURLY_QUOTES, "\u2019", "'", 2),
                tc.CharHit("unmappable", "\U0001f3b5", None, 2),
            ),
        )


class PresetAndOverrideBehaviorTest(unittest.TestCase):
    """Presets, `report`/`ignore` overrides, `unmappable`, and `keep_values`."""

    def test_three_presets_behave_distinctly_on_mixed_text(self) -> None:
        sample = "H\u2082O\u00a0\u2014\u00a0Caf\u00e9\u2019s \u6771\u4eac"

        folded_ko, hits_ko = tc.classify_and_fold(
            sample, tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)
        )
        self.assertEqual(folded_ko, "H2O - Cafe's \u6771\u4eac")
        self.assertEqual(
            {h.kind for h in hits_ko},
            {
                ct.CharKind.COMPATIBILITY,
                ct.CharKind.INVISIBLE,
                ct.CharKind.DASHES_ELLIPSIS,
                ct.CharKind.ACCENTS,
                ct.CharKind.CURLY_QUOTES,
                "unmappable",
            },
        )

        folded_ka, hits_ka = tc.classify_and_fold(
            sample, tc.rules_for_preset(ct.CharPreset.KEYS_AND_ACCENTS)
        )
        self.assertEqual(folded_ka, "H2O - Caf\u00e9's \u6771\u4eac")
        self.assertNotIn(ct.CharKind.ACCENTS, {h.kind for h in hits_ka})
        self.assertEqual(
            [h.before for h in hits_ka if h.kind == "unmappable"],
            ["\u6771", "\u4eac"],
        )

        folded_mac, hits_mac = tc.classify_and_fold(
            sample, tc.rules_for_preset(ct.CharPreset.MAC_KEYBOARD)
        )
        self.assertEqual(folded_mac, "H2O \u2014 Caf\u00e9\u2019s \u6771\u4eac")
        self.assertEqual(
            {h.kind for h in hits_mac},
            {ct.CharKind.COMPATIBILITY, ct.CharKind.INVISIBLE, "unmappable"},
        )

    def test_report_override_emits_hits_without_modifying_text(self) -> None:
        rules = tc.rules_for_preset(
            ct.CharPreset.KEYS_ONLY,
            overrides={
                ct.CharKind.CURLY_QUOTES: ct.CharAction.REPORT,
                ct.CharKind.ACCENTS: ct.CharAction.REPORT,
            },
        )
        sample = "Caf\u00e9\u2019s"
        folded, hits = tc.classify_and_fold(sample, rules)
        self.assertEqual(folded, sample)
        self.assertEqual(
            hits,
            (
                tc.CharHit(ct.CharKind.CURLY_QUOTES, "\u2019", "'", 1),
                tc.CharHit(ct.CharKind.ACCENTS, "\u00e9", "e", 1),
            ),
        )

    def test_unmappable_characters_are_reported_and_never_mangled(self) -> None:
        rules = tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)
        # CJK, emoji, non-decomposing Latin, Cyrillic+combining, standalone combining,
        # punctuation+combining, non-ASCII NFKC (fraction, micro, long-s-dot).
        sample = (
            "\u6771\U0001f3b5\u00f8\u00df\u0416\u0301\u0308!\u0301\u00bc\u00b5\u1e9b"
        )
        folded, hits = tc.classify_and_fold(sample, rules)
        self.assertEqual(folded, sample)
        self.assertTrue(all(h.kind == "unmappable" and h.after is None for h in hits))
        self.assertEqual(
            sum(h.count for h in hits), len(sample) - 1
        )  # excludes ASCII '!'

    def test_cross_stage_combining_sequences_are_idempotent(self) -> None:
        rules = tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)
        for sample, expected in (
            ("e\u200b\u0301", "e"),
            ("\ufb01\u0301", "fi"),
            ("\u00a0\u0301", " \u0301"),
        ):
            first, _ = tc.classify_and_fold(sample, rules)
            self.assertEqual(first, expected)
            second, _ = tc.classify_and_fold(first, rules)
            self.assertEqual(second, first)

    def test_inspect_text_value_honors_keep_values_and_sets_changed(self) -> None:
        rules = tc.rules_for_preset(
            ct.CharPreset.KEYS_ONLY,
            keep_values=frozenset({"Caf\u00e9"}),
        )
        kept = tc.inspect_text_value("TIT2", "Caf\u00e9", rules)
        self.assertEqual(
            kept,
            tc.TextCheck(
                frame_key="TIT2",
                before="Caf\u00e9",
                after="Caf\u00e9",
                hits=(),
                changed=False,
            ),
        )

        changed = tc.inspect_text_value("TIT2", "Caf\u00e9 Noir", rules)
        self.assertEqual(changed.before, "Caf\u00e9 Noir")
        self.assertEqual(changed.after, "Cafe Noir")
        self.assertTrue(changed.changed)
        self.assertEqual(
            changed.hits,
            (tc.CharHit(ct.CharKind.ACCENTS, "\u00e9", "e", 1),),
        )

        report_only = tc.rules_for_preset(
            ct.CharPreset.KEYS_ONLY,
            overrides={ct.CharKind.ACCENTS: ct.CharAction.REPORT},
        )
        reported = tc.inspect_text_value("TALB", "Caf\u00e9", report_only)
        self.assertFalse(reported.changed)
        self.assertEqual(reported.after, "Caf\u00e9")
        self.assertEqual(len(reported.hits), 1)

    def test_result_dataclasses_are_frozen(self) -> None:
        hit = tc.CharHit(ct.CharKind.ACCENTS, "\u00e9", "e", 1)
        check = tc.TextCheck("TIT2", "\u00e9", "e", (hit,), True)
        with self.assertRaises(FrozenInstanceError):
            hit.count = 2  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            check.changed = False  # type: ignore[misc]


class ClassifyAndFoldFuzzTest(unittest.TestCase):
    """Hypothesis property tests for `ts_chars.classify_and_fold`."""

    @given(st.text(max_size=128))
    def test_fuzz_classify_and_fold(self, text: str) -> None:
        # 1. All-fix (`keys-only`) never crashes and is strictly idempotent.
        fix_rules = tc.rules_for_preset(ct.CharPreset.KEYS_ONLY)
        folded, hits = tc.classify_and_fold(text, fix_rules)
        folded_twice, _ = tc.classify_and_fold(folded, fix_rules)
        self.assertEqual(folded_twice, folded)
        for hit in hits:
            self.assertGreaterEqual(hit.count, 1)
            self.assertNotEqual(hit.before, "")
            if hit.kind == "unmappable":
                self.assertIsNone(hit.after)
            else:
                self.assertIsNotNone(hit.after)

        # 2. Report-only never mutates text.
        report_rules = ct.CharRules(
            preset=ct.CharPreset.KEYS_ONLY,
            actions={kind: ct.CharAction.REPORT for kind in ct.CharKind},
        )
        reported_text, _ = tc.classify_and_fold(text, report_rules)
        self.assertEqual(reported_text, text)

        # 3. Ignore-all never mutates text and never emits non-unmappable hits.
        ignore_rules = ct.CharRules(
            preset=ct.CharPreset.MAC_KEYBOARD,
            actions={kind: ct.CharAction.IGNORE for kind in ct.CharKind},
        )
        ignored_text, ignored_hits = tc.classify_and_fold(text, ignore_rules)
        self.assertEqual(ignored_text, text)
        self.assertTrue(all(h.kind == "unmappable" for h in ignored_hits))


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
