"""Tests for the `sort_fields` fix scope in `ts_text_checks` (ruling R25).

A sort frame is rewritten only when it is a near-copy of its display frame, or of
one of the accepted inversion styles: equal after casefolding and normalizing
whitespace. Any other disagreement is a legitimate sort reading (a phonetic name, an
added article) and is only reported, whatever the configured action.
"""

from __future__ import annotations

import sys
import unittest
from collections.abc import Mapping
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_consistency_rules as cr  # noqa: E402 - import follows ts_located bootstrap
import ts_text_checks as tc  # noqa: E402 - import follows ts_located bootstrap

Action = cr.CheckAction
#: A display artist written in Japanese script, sorted by its Latin reading.
_JAPANESE_ARTIST = "宇多田ヒカル"


def _sort_findings(
    frames: Mapping[str, str], action: cr.CheckAction = Action.FIX
) -> list[tuple[str, str, cr.CheckAction]]:
    """Run only `sort_fields` at *action*; return (frame, after, action) per finding."""
    actions = {check: Action.IGNORE for check in cr.ConsistencyCheck}
    actions[cr.ConsistencyCheck.SORT_FIELDS] = action
    rules = cr.ConsistencyRules(actions=actions)
    findings = tc.check_track_text(frames, rules, cr.CapitalizationRules())
    return [(f.frame_key, f.after, f.action) for f in findings]


class SortFieldsFixScopeTest(unittest.TestCase):
    """`fix` rewrites near-copies only; real disagreements stay reports."""

    def test_phonetic_reading_is_reported_not_fixed(self) -> None:
        frames = {"TPE1": _JAPANESE_ARTIST, "TSOP": "Utada Hikaru"}
        self.assertEqual(
            _sort_findings(frames), [("TSOP", _JAPANESE_ARTIST, Action.REPORT)]
        )

    def test_added_sort_prefix_is_reported_not_fixed(self) -> None:
        frames = {"TALB": "Live at Leeds", "TSOA": "Who, The - Live at Leeds"}
        self.assertEqual(
            _sort_findings(frames), [("TSOA", "Live at Leeds", Action.REPORT)]
        )

    def test_case_or_spacing_copy_of_the_display_is_fixed(self) -> None:
        for sort in ("john smith", "JOHN  SMITH", " John\tSmith "):
            with self.subTest(sort=sort):
                frames = {"TPE1": "John Smith", "TSOP": sort}
                self.assertEqual(
                    _sort_findings(frames), [("TSOP", "John Smith", Action.FIX)]
                )

    def test_near_copy_of_an_inversion_is_fixed_to_that_inversion(self) -> None:
        cases = (
            ({"TPE1": "John Smith", "TSOP": "smith,  john"}, "Smith, John"),
            ({"TALB": "The Album", "TSOA": "ALBUM, THE"}, "Album, The"),
        )
        for frames, expected in cases:
            with self.subTest(frames=frames):
                (finding,) = _sort_findings(frames)
                self.assertEqual(finding[1:], (expected, Action.FIX))

    def test_report_action_stays_report_for_a_near_copy(self) -> None:
        frames = {"TPE1": "John Smith", "TSOP": "john smith"}
        self.assertEqual(
            _sort_findings(frames, Action.REPORT),
            [("TSOP", "John Smith", Action.REPORT)],
        )

    def test_all_fix_rules_still_only_report_a_real_disagreement(self) -> None:
        frames = {"TPE1": "Artist", "TSOP": "Other"}
        findings = tc.check_track_text(
            frames,
            cr.ConsistencyRules(actions={c: Action.FIX for c in cr.ConsistencyCheck}),
            cr.CapitalizationRules(),
        )
        self.assertEqual([f.action for f in findings], [Action.REPORT])
        self.assertEqual(findings[0].before, "Other")


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
