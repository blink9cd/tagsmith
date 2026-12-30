"""Untypable character classifier and deterministic folder for tagsmith text frames.

Classifies non-ASCII and typographic characters into five policy-controlled kinds
(`compatibility`, `curly-quotes`, `dashes-ellipsis`, `invisible`, `accents`) plus
`unmappable` for characters outside the chosen preset that have no plain ASCII mapping.
Pure: no I/O, no external dependencies beyond the Python standard library and
`ts_char_types`.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from ts_char_types import CharAction, CharKind, CharPreset, CharRules

#: Hit kind vocabulary: one of the five rule-controlled kinds or `unmappable`.
HitKind = CharKind | Literal["unmappable"]
#: Internal aggregation key for `CharHit` counts.
_HitKey = tuple[HitKind, str, str | None]

#: Printable ASCII code point bounds (space through tilde).
_ASCII_PRINTABLE_MIN = 0x20
_ASCII_PRINTABLE_MAX = 0x7E
#: Unicode general category for nonspacing combining marks.
_NONSPACING_MARK = "Mn"

#: Invisible/format characters mapped to empty string or plain ASCII space.
#: Checked before NFKC so NBSP / narrow NBSP classify as `INVISIBLE`, not `COMPATIBILITY`.
_INVISIBLE_MAP: Mapping[str, str] = MappingProxyType(
    {
        "\u200b": "",  # ZERO WIDTH SPACE (ZWSP)
        "\u200c": "",  # ZERO WIDTH NON-JOINER (ZWNJ)
        "\u200d": "",  # ZERO WIDTH JOINER (ZWJ)
        "\ufeff": "",  # BYTE ORDER MARK (BOM)
        "\u00ad": "",  # SOFT HYPHEN (SHY)
        "\u00a0": " ",  # NO-BREAK SPACE (NBSP)
        "\u202f": " ",  # NARROW NO-BREAK SPACE
    }
)

#: Typographic single and double quotation marks mapped to straight ASCII quotes.
_CURLY_QUOTE_MAP: Mapping[str, str] = MappingProxyType(
    {
        "\u2018": "'",  # LEFT SINGLE QUOTATION MARK
        "\u2019": "'",  # RIGHT SINGLE QUOTATION MARK
        "\u201a": "'",  # SINGLE LOW-9 QUOTATION MARK
        "\u201b": "'",  # SINGLE HIGH-REVERSED-9 QUOTATION MARK
        "\u201c": '"',  # LEFT DOUBLE QUOTATION MARK
        "\u201d": '"',  # RIGHT DOUBLE QUOTATION MARK
        "\u201e": '"',  # DOUBLE LOW-9 QUOTATION MARK
        "\u201f": '"',  # DOUBLE HIGH-REVERSED-9 QUOTATION MARK
    }
)

#: Typographic hyphens, dashes, and horizontal ellipsis mapped to ASCII hyphen or three dots.
#: Checked before NFKC so non-breaking hyphen and ellipsis classify as `DASHES_ELLIPSIS`,
#: not `COMPATIBILITY`.
_DASH_ELLIPSIS_MAP: Mapping[str, str] = MappingProxyType(
    {
        "\u2010": "-",  # HYPHEN
        "\u2011": "-",  # NON-BREAKING HYPHEN
        "\u2013": "-",  # EN DASH
        "\u2014": "-",  # EM DASH
        "\u2015": "-",  # HORIZONTAL BAR
        "\u2026": "...",  # HORIZONTAL ELLIPSIS
    }
)

#: Default per-kind actions for each named character preset.
PRESET_ACTIONS: Mapping[CharPreset, Mapping[CharKind, CharAction]] = MappingProxyType(
    {
        CharPreset.KEYS_ONLY: MappingProxyType(
            {
                CharKind.COMPATIBILITY: CharAction.FIX,
                CharKind.CURLY_QUOTES: CharAction.FIX,
                CharKind.DASHES_ELLIPSIS: CharAction.FIX,
                CharKind.INVISIBLE: CharAction.FIX,
                CharKind.ACCENTS: CharAction.FIX,
            }
        ),
        CharPreset.KEYS_AND_ACCENTS: MappingProxyType(
            {
                CharKind.COMPATIBILITY: CharAction.FIX,
                CharKind.CURLY_QUOTES: CharAction.FIX,
                CharKind.DASHES_ELLIPSIS: CharAction.FIX,
                CharKind.INVISIBLE: CharAction.FIX,
                CharKind.ACCENTS: CharAction.IGNORE,
            }
        ),
        CharPreset.MAC_KEYBOARD: MappingProxyType(
            {
                CharKind.COMPATIBILITY: CharAction.FIX,
                CharKind.CURLY_QUOTES: CharAction.IGNORE,
                CharKind.DASHES_ELLIPSIS: CharAction.IGNORE,
                CharKind.INVISIBLE: CharAction.FIX,
                CharKind.ACCENTS: CharAction.IGNORE,
            }
        ),
    }
)


@dataclass(frozen=True)
class CharHit:
    """Aggregated record of a classified character or accent cluster within a value."""

    kind: HitKind
    before: str
    after: str | None
    count: int


@dataclass(frozen=True)
class TextCheck:
    """Inspection result for a single text frame value under a `CharRules` policy."""

    frame_key: str
    before: str
    after: str
    hits: tuple[CharHit, ...]
    changed: bool


def rules_for_preset(
    preset: CharPreset,
    *,
    overrides: Mapping[CharKind, CharAction] | None = None,
    keep_values: frozenset[str] = frozenset(),
) -> CharRules:
    """Build a `CharRules` policy from *preset* with optional per-kind *overrides*."""
    actions = dict(PRESET_ACTIONS[preset])
    if overrides:
        actions.update(overrides)
    return CharRules(preset=preset, actions=actions, keep_values=keep_values)


def _is_printable_ascii(text: str) -> bool:
    """Return True when *text* is non-empty printable ASCII (`0x20..0x7E`)."""
    return bool(text) and all(
        _ASCII_PRINTABLE_MIN <= ord(ch) <= _ASCII_PRINTABLE_MAX for ch in text
    )


def _is_ascii_letters(text: str) -> bool:
    """Return True when *text* is non-empty ASCII Latin letters (`A-Z`, `a-z`)."""
    return bool(text) and all(("A" <= ch <= "Z") or ("a" <= ch <= "z") for ch in text)


def _classify_single(ch: str) -> tuple[CharKind, str] | None:
    """Classify a single non-accent character, returning `(kind, replacement)` or None."""
    if ch in _INVISIBLE_MAP:
        return (CharKind.INVISIBLE, _INVISIBLE_MAP[ch])
    if ch in _CURLY_QUOTE_MAP:
        return (CharKind.CURLY_QUOTES, _CURLY_QUOTE_MAP[ch])
    if ch in _DASH_ELLIPSIS_MAP:
        return (CharKind.DASHES_ELLIPSIS, _DASH_ELLIPSIS_MAP[ch])
    if not ch.isascii():
        folded = unicodedata.normalize("NFKC", ch)
        if folded != ch and _is_printable_ascii(folded):
            return (CharKind.COMPATIBILITY, folded)
    return None


def _fold_latin_accent(cluster: str) -> str | None:
    """Strip combining marks from *cluster* if it represents a Latin accented letter."""
    decomposed = unicodedata.normalize("NFD", cluster)
    stripped = "".join(
        ch for ch in decomposed if unicodedata.category(ch) != _NONSPACING_MARK
    )
    if stripped != cluster and _is_ascii_letters(stripped):
        return stripped
    return None


def _record_hit(
    counts: dict[_HitKey, int],
    kind: HitKind,
    before: str,
    after: str | None,
) -> None:
    """Increment the occurrence count for `(kind, before, after)` in *counts*."""
    key: _HitKey = (kind, before, after)
    counts[key] = counts.get(key, 0) + 1


def _apply_action(
    kind: CharKind,
    before: str,
    after: str,
    action: CharAction,
    counts: dict[_HitKey, int],
) -> str:
    """Apply *action* for a matched character or cluster and return the emitted text."""
    if action is CharAction.FIX:
        _record_hit(counts, kind, before, after)
        return after
    if action is CharAction.REPORT:
        _record_hit(counts, kind, before, after)
        return before
    return before


def _fold_single_pass(
    text: str,
    rules: CharRules,
    counts: dict[_HitKey, int],
) -> str:
    """Run pass 1: classify and fold invisible, quote, dash/ellipsis, and NFKC chars."""
    out: list[str] = []
    for ch in text:
        classified = _classify_single(ch)
        if classified is None:
            out.append(ch)
            continue
        kind, replacement = classified
        out.append(_apply_action(kind, ch, replacement, rules.actions[kind], counts))
    return "".join(out)


def _fold_accent_pass(
    text: str,
    rules: CharRules,
    counts: dict[_HitKey, int],
) -> str:
    """Run pass 2: fold Latin accent clusters and report remaining non-ASCII as unmappable."""
    out: list[str] = []
    accent_action = rules.actions[CharKind.ACCENTS]
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        # Characters kept by pass 1 (`REPORT`/`IGNORE`) are already classified, not unmappable.
        if _classify_single(ch) is not None:
            out.append(ch)
            i += 1
            continue
        if unicodedata.category(ch) != _NONSPACING_MARK:
            j = i + 1
            while j < length and unicodedata.category(text[j]) == _NONSPACING_MARK:
                j += 1
            if j > i + 1 or not ch.isascii():
                cluster = text[i:j]
                folded = _fold_latin_accent(cluster)
                if folded is not None:
                    out.append(
                        _apply_action(
                            CharKind.ACCENTS, cluster, folded, accent_action, counts
                        )
                    )
                    i = j
                    continue
        out.append(ch)
        if not ch.isascii():
            _record_hit(counts, "unmappable", ch, None)
        i += 1
    return "".join(out)


# fuzz-target
def classify_and_fold(text: str, rules: CharRules) -> tuple[str, tuple[CharHit, ...]]:
    """Classify untypable characters in *text* and fold those whose kind is `FIX`.

    Runs in two ordered passes (single-character kinds first, then Latin accent clusters
    and `unmappable` detection) so removing an invisible separator or expanding a
    compatibility ligature before a combining mark remains strictly idempotent.
    """
    counts: dict[_HitKey, int] = {}
    after_single = _fold_single_pass(text, rules, counts)
    folded = _fold_accent_pass(after_single, rules, counts)
    hits = tuple(
        CharHit(kind=kind, before=before, after=after, count=count)
        for (kind, before, after), count in counts.items()
    )
    return folded, hits


def inspect_text_value(frame_key: str, text: str, rules: CharRules) -> TextCheck:
    """Inspect *text* for *frame_key* under *rules*, honoring `rules.keep_values`."""
    if text in rules.keep_values:
        return TextCheck(
            frame_key=frame_key,
            before=text,
            after=text,
            hits=(),
            changed=False,
        )
    after, hits = classify_and_fold(text, rules)
    return TextCheck(
        frame_key=frame_key,
        before=text,
        after=after,
        hits=hits,
        changed=(after != text),
    )
