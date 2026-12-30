"""Pure per-track text checks for tagsmith: whitespace, featuring, sort fields, case.

`check_track_text` takes one track's text frames, keyed by ID3 frame id, and returns a
`TextCheckFinding` for each value a check would change. The checks run in a fixed order:
whitespace, featuring, capitalization, then sort_fields, which runs last so a sort frame
mirrors its display frame's final value and a second run proposes nothing. A `fix`
finding's `after`
becomes the frame's working value for every later check, so the last `fix` finding for a
frame is exactly what an integrator writes. A `report` finding never feeds later checks,
because nothing applies it; an `ignore` check emits nothing. Under ruling R25 a
`sort_fields` disagreement is a `fix` only when the sort value is a near-copy of its
display (or of an accepted inversion); any other is emitted as `report`, whatever the
configured action, so an integrator that writes only `fix` findings leaves it alone.
Applying findings is the caller's job: this module does no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ts_consistency_rules import (
    CapitalizationRules,
    CheckAction,
    ConsistencyCheck,
    ConsistencyRules,
)

#: The checks this module owns, in the order `check_track_text` runs them.
TEXT_CHECKS: Final = (
    ConsistencyCheck.WHITESPACE,
    ConsistencyCheck.FEATURING,
    ConsistencyCheck.CAPITALIZATION,
    ConsistencyCheck.SORT_FIELDS,
)
#: Frames the whitespace check normalizes, in the order findings are emitted.
WHITESPACE_FRAMES: Final = (
    "TIT2",
    "TPE1",
    "TPE2",
    "TALB",
    "TCON",
    "TSOA",
    "TSOP",
    "TSO2",
    "TSOT",
)
#: The title frame, the only one the featuring check edits.
TITLE_FRAME: Final = "TIT2"
#: (sort frame, display frame) pairs the sort_fields check compares, in order.
SORT_PAIRS: Final = (
    ("TSOA", "TALB"),
    ("TSOP", "TPE1"),
    ("TSO2", "TPE2"),
    ("TSOT", "TIT2"),
)
#: Frames the capitalization check holds to English title case.
CAPITALIZATION_FRAMES: Final = ("TIT2", "TALB")
#: Sort frames for people, where "Smith, John" style is accepted (ruling R10).
PERSON_SORT_FRAMES: Final = frozenset({"TSOP", "TSO2"})

#: Words title case lowercases unless first, last, or after a colon or dash.
MINOR_WORDS: Final = frozenset(
    "a an and as at but by for if in nor of on or so the to up yet".split()
)
#: Standalone tokens that start a new title-case phrase: hyphen, en dash, em dash.
_DASHES: Final = frozenset({"-", "\u2013", "\u2014"})
#: Words that, right before a feat token inside a group, mark the group as a version
#: whose trailing clause is a credit: `(X Remix feat. Y)`.
VERSION_MARKERS: Final = frozenset(
    {"remix", "mix", "edit", "version", "live", "dub", "rework", "acoustic"}
)

_SPACE_RUN: Final = re.compile(r" {2,}")
#: A featuring token with whitespace before and after it, dot optional.
_FEAT_TOKEN: Final = r"(?:feat\.?|ft\.?|featuring)"
#: A group whose content opens with a featuring token: the whole group is a credit.
_LEADING_FEAT: Final = re.compile(rf"\s*{_FEAT_TOKEN}\s+\S", re.IGNORECASE)
#: The first feat token after other text inside one group.
_INNER_FEAT: Final = re.compile(rf"\s{_FEAT_TOKEN}\s+\S", re.IGNORECASE)
#: One flat bracket group with any whitespace before it.
_GROUP: Final = re.compile(r"(\s*)([(\[])([^()\[\]]*)([)\]])")
#: A bare trailing credit: the dot is required on feat/ft, so "A Feat of Strength" stays.
_BARE_FEAT: Final = re.compile(
    r"\s+(?:feat\.|ft\.|featuring)\s+[^()\[\]\s][^()\[\]]*$", re.IGNORECASE
)
#: A separator left dangling at the end once a bare credit after it is removed.
_DANGLING_SEPARATOR: Final = re.compile("\\s+[-\u2013\u2014]$")
#: Any character other than whitespace or a dash separator: a credit's real prefix.
_PREFIX_CONTENT: Final = re.compile("[^\\s\\-\u2013\u2014]")
_CLOSERS: Final = {"(": ")", "[": "]"}
_LAST_WORD: Final = re.compile(r"([^\W_]+)[^\w]*$")
#: Display values that may be sorted with their article moved to the end.
_ARTICLE_DISPLAY: Final = re.compile(r"(The|An|A) (\S.*)", re.IGNORECASE | re.DOTALL)
#: A sort value already in inverted style, such as "Strokes, The".
_INVERTED_SORT: Final = re.compile(r".+, (?:The|An|A)", re.IGNORECASE | re.DOTALL)
#: A sort value in person-name style: one word, comma, the rest ("Smith, John").
#: Article-inverted values also match, so `_INVERTED_SORT` is checked first.
_PERSON_SORT: Final = re.compile(r"[^\s,]+, \S.*", re.DOTALL)
_WORD: Final = re.compile(r"\S+")


@dataclass(frozen=True)
class TextCheckFinding:
    """One text value a check would change, with the action configured for it."""

    check: ConsistencyCheck
    frame_key: str
    before: str
    after: str
    action: CheckAction
    message: str


def normalize_whitespace(text: str) -> str:
    """Trim leading and trailing whitespace and collapse runs of 2+ spaces to one."""
    return _SPACE_RUN.sub(" ", text.strip())


def _has_flat_brackets(title: str) -> bool:
    """Return whether every bracket in *title* closes, matches, and nests no deeper."""
    open_char = ""
    for char in title:
        if char in _CLOSERS:
            if open_char:
                return False
            open_char = char
        elif char in ")]":
            if not open_char or _CLOSERS[open_char] != char:
                return False
            open_char = ""
    return not open_char


def _last_word(text: str) -> str:
    """Return the last alphanumeric word of *text*, lowercased, or "" when none."""
    match = _LAST_WORD.search(text)
    return match.group(1).lower() if match is not None else ""


def _strip_group(match: re.Match[str]) -> str:
    """Return a bracket group with its featuring credit removed, when decidable.

    `_has_flat_brackets` already rejected mismatched pairs, so *opener* and *closer*
    always match here.
    """
    space, opener, content, closer = match.groups()
    if not match.string[: match.start()].strip():
        return match.group(0)
    if _LEADING_FEAT.match(content):
        # "(Ft Lauderdale Mix)" reads as a place-named version, not a credit.
        return match.group(0) if _last_word(content) in VERSION_MARKERS else ""
    inner = _INNER_FEAT.search(content)
    if inner is None or _last_word(content[: inner.start()]) not in VERSION_MARKERS:
        return match.group(0)
    return f"{space}{opener}{content[: inner.start()].rstrip()}{closer}"


def _strip_once(title: str) -> str:
    """Remove each featuring group, then a bare trailing credit, in one pass."""
    stripped = _GROUP.sub(_strip_group, title)
    bare = _BARE_FEAT.search(stripped)
    if bare is None:
        return stripped
    kept = _DANGLING_SEPARATOR.sub("", stripped[: bare.start()])
    # Guard on what is left after the separator goes: " - feat. X" has no title text.
    return kept if _PREFIX_CONTENT.search(kept) else stripped


# fuzz-target
def strip_featuring(title: str) -> str:
    """Return *title* without its featuring credits, or unchanged when undecidable.

    Removes `(feat. X)`, `[ft X]`, `(featuring X)` groups (dot optional, any case),
    unless the group ends in a `VERSION_MARKERS` word (`(Ft Lauderdale Mix)` stays).
    Strips the feat clause of a mixed group only when the word right before the token
    is a version marker (`(X Remix feat. Y)` -> `(X Remix)`); `(Live at Ft. Worth)`
    stays. Removes a bare trailing `feat. X`, `ft. X` or `featuring X` and any dangling
    dash separator before it. Per ruling R9 the bare form is stripped as the spec lists
    it, so a place name pays for it: "Live in Ft. Lauderdale" becomes "Live in".
    Keeps `(Live)`-style groups. Leaves the title unchanged when brackets are
    unbalanced or nested, when a credit has no text before it, or when a bare credit
    is followed by a bracket group. Repeats to a fixpoint, so the result is
    idempotent; every pass only removes text, so it ends.
    """
    if not _has_flat_brackets(title):
        return title
    current = title
    while True:
        stripped = _strip_once(current)
        if stripped == current:
            return current
        current = stripped


def _invert_article(display: str) -> str | None:
    """Return "X, The" for a display "The X" (also A and An), or None without one."""
    match = _ARTICLE_DISPLAY.fullmatch(display)
    if match is None:
        return None
    return f"{match.group(2)}, {match.group(1)}"


def _invert_person(display: str) -> str | None:
    """Return "Smith, John" for a display "John Smith", or None for one word."""
    rest, space, last = display.rpartition(" ")
    if not space or not rest.strip() or not last:
        return None
    return f"{last}, {rest}"


def expected_sort_value(display: str, existing_sort: str) -> str:
    """Return the sort value *display* should have, keeping *existing_sort*'s style.

    An article-inverted existing value ("Old, The") keeps that inversion when
    *display* opens with an article; otherwise the sort value mirrors *display*.
    Person-name inversion ("Smith, John") depends on the frame, which this function
    cannot see, so `check_track_text` applies it for the artist sort pairs only.
    """
    article = _invert_article(display)
    if article is not None and _INVERTED_SORT.fullmatch(existing_sort):
        return article
    return display


def _person_sort_value(display: str, existing_sort: str) -> str | None:
    """Return *display* person-inverted when *existing_sort* uses that style.

    Returns None when *existing_sort* is article-inverted (that style wins), is not
    in person-name style, or *display* is a single word.
    """
    if _INVERTED_SORT.fullmatch(existing_sort):
        return None
    if not _PERSON_SORT.fullmatch(existing_sort):
        return None
    return _invert_person(display)


def _protected_spans(text: str, exceptions: frozenset[str]) -> list[tuple[int, int]]:
    """Return the spans of *text* matching an exception, case-insensitively."""
    spans: list[tuple[int, int]] = []
    for exception in exceptions:
        pattern = rf"(?<!\w){re.escape(exception)}(?!\w)"
        spans.extend(m.span() for m in re.finditer(pattern, text, re.IGNORECASE))
    return spans


def _is_protected(span: tuple[int, int], protected: list[tuple[int, int]]) -> bool:
    """Return whether *span* overlaps any protected span."""
    return any(start < span[1] and span[0] < end for start, end in protected)


def _case_word(word: str, *, starts_phrase: bool, is_last: bool) -> str:
    """Return one word in title case; acronyms and mixed case are kept as written."""
    letters = [char for char in word if char.isalpha()]
    lead = len(word) - len(word.lstrip("\"'([{"))
    if lead == len(word) or not word[lead].isalpha():
        return word
    if len(letters) >= 2 and all(char.isupper() for char in letters):
        return word
    if any(char.isupper() for char in word[lead + 1 :]):
        return word
    core = word.strip("\"'([{)]}.,;:!?").lower()
    if core in MINOR_WORDS and not starts_phrase and not is_last:
        return word.lower()
    return f"{word[:lead]}{word[lead].upper()}{word[lead + 1 :]}"


def to_title_case(text: str, exceptions: frozenset[str] = frozenset()) -> str:
    """Return *text* in English title case.

    Minor words (`MINOR_WORDS`) are lowercased unless first, last, or after a colon or
    a standalone dash; acronyms and mixed-case words are kept; and any word overlapping
    a case-insensitive match of an exception phrase is left exactly as written.
    """
    words = list(_WORD.finditer(text))
    protected = _protected_spans(text, exceptions)
    pieces: list[str] = []
    cursor = 0
    previous = ""
    for index, match in enumerate(words):
        word = match.group(0)
        if not _is_protected(match.span(), protected):
            starts_phrase = index == 0 or previous.endswith(":") or previous in _DASHES
            word = _case_word(
                word, starts_phrase=starts_phrase, is_last=index == len(words) - 1
            )
        pieces.append(text[cursor : match.start()] + word)
        cursor = match.end()
        previous = match.group(0)
    pieces.append(text[cursor:])
    return "".join(pieces)


def _loose(text: str) -> str:
    """Return *text* casefolded with every whitespace run collapsed to one space."""
    return " ".join(text.split()).casefold()


def _accepted_sorts(display: str, *, person_style: bool) -> tuple[str, ...]:
    """Return the sort values accepted for *display*: itself, then its inversions."""
    inversions = [_invert_article(display)]
    if person_style:
        inversions.append(_invert_person(display))
    return (display, *(value for value in inversions if value is not None))


def _sort_target(
    sort: str, display: str, *, person_style: bool
) -> tuple[str, bool] | None:
    """Return (proposed sort value, fixable), or None when *sort* already agrees.

    Compares against the whitespace-normalized display, so a whitespace defect the
    whitespace check only reported is never copied into a clean sort frame. Exact
    and article-inverted values are always accepted; with *person_style* (the
    artist pairs) person-name inversion is accepted and preserved as well. Per
    ruling R25 a value is fixable only when it is a near-copy of an accepted form
    (equal after `_loose`), and is then fixed to that form; any other disagreement
    may be a deliberate reading ("Utada Hikaru" for a name in Japanese script), so
    its proposal, which keeps the existing inversion style, is only reported.
    """
    clean = normalize_whitespace(display)
    accepted = _accepted_sorts(clean, person_style=person_style)
    if not clean or sort in accepted:
        return None
    near = next((form for form in accepted if _loose(form) == _loose(sort)), None)
    if near is not None:
        return near, True
    person = _person_sort_value(clean, sort) if person_style else None
    proposal = person if person is not None else expected_sort_value(clean, sort)
    return proposal, False


class _Evaluator:
    """Collects findings while threading fixed values through the checks in order."""

    def __init__(
        self, frames: Mapping[str, str], consistency: ConsistencyRules
    ) -> None:
        """Start from a copy of *frames* under *consistency*'s actions."""
        self.working = dict(frames)
        self.actions = consistency.actions
        self.findings: list[TextCheckFinding] = []

    def propose(
        self,
        check: ConsistencyCheck,
        key: str,
        after: str,
        message: str,
        *,
        fixable: bool = True,
    ) -> None:
        """Record a finding when *after* differs; a fix updates the working value.

        A finding that is not *fixable* is reported even under a `fix` action.
        """
        action = self.actions[check]
        before = self.working[key]
        if action is CheckAction.IGNORE or after == before:
            return
        if not fixable:
            action = CheckAction.REPORT
        self.findings.append(
            TextCheckFinding(check, key, before, after, action, f"{key}: {message}")
        )
        if action is CheckAction.FIX:
            self.working[key] = after


def check_track_text(
    frames: Mapping[str, str],
    consistency: ConsistencyRules,
    capitalization: CapitalizationRules,
) -> tuple[TextCheckFinding, ...]:
    """Run the four per-track text checks over *frames* in their fixed order.

    Frames absent from *frames* are never checked or invented; keys outside the
    checked frame ids are ignored.
    """
    run = _Evaluator(frames, consistency)
    for key in (k for k in WHITESPACE_FRAMES if k in frames):
        after = normalize_whitespace(run.working[key])
        run.propose(ConsistencyCheck.WHITESPACE, key, after, "trim and collapse spaces")
    if TITLE_FRAME in frames:
        after = strip_featuring(run.working[TITLE_FRAME])
        run.propose(ConsistencyCheck.FEATURING, TITLE_FRAME, after, "featuring credit")
    for key in (k for k in CAPITALIZATION_FRAMES if k in frames):
        after = to_title_case(run.working[key], capitalization.exceptions)
        run.propose(ConsistencyCheck.CAPITALIZATION, key, after, "not in title case")
    for sort_key, display_key in SORT_PAIRS:
        if sort_key in frames and display_key in frames:
            target = _sort_target(
                run.working[sort_key],
                run.working[display_key],
                person_style=sort_key in PERSON_SORT_FRAMES,
            )
            if target is not None:
                after, fixable = target
                message = f"sort value disagrees with {display_key}"
                run.propose(
                    ConsistencyCheck.SORT_FIELDS,
                    sort_key,
                    after,
                    message,
                    fixable=fixable,
                )
    return tuple(run.findings)
