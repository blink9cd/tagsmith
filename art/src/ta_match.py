"""Does a candidate name the album the tags name? Exact, another edition, or no.

Names are compared after folding case, compatibility forms, and punctuation, and
dropping a leading "The". Titles that differ only by edition words ("Deluxe",
"Remaster", "Expanded", with any year beside them) are another edition, in either
direction: the candidate adds one the tags lack, lacks one the tags carry, or carries a
different edition parenthetical. Another edition is ranked after exact matches, never
dropped.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import Candidate, MatchKind, Query

#: Words that mark another edition of the same album.
EDITION_WORDS: Final = frozenset(
    {
        "deluxe",
        "remaster",
        "remastered",
        "expanded",
        "edition",
        "anniversary",
        "bonus",
        "special",
        "reissue",
        "version",
    }
)
_YEAR: Final = re.compile(r"^(19|20)\d\d$")


# fuzz-target
def normalize_name(text: str) -> str:
    """Fold *text*: NFKC, casefold, NFKC, punctuation to spaces, no leading "The"."""
    folded = unicodedata.normalize(
        "NFKC", unicodedata.normalize("NFKC", text).casefold()
    )
    words = "".join(char if char.isalnum() else " " for char in folded).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _core(words: list[str]) -> list[str]:
    """*words* without edition words or years."""
    return [w for w in words if w not in EDITION_WORDS and not _YEAR.match(w)]


def match_kind(query: Query, candidate: Candidate) -> MatchKind | None:
    """How *candidate*'s names match *query*'s, or None when they name another album."""
    if normalize_name(candidate.artist) != normalize_name(query.artist):
        return None
    want = normalize_name(query.album).split()
    got = normalize_name(candidate.album).split()
    if got == want:
        return MatchKind.EXACT
    # An edition word on either side (or another year beside one) marks
    # another edition, ranked after exact matches and never dropped; the core title
    # (edition words and years removed) must still be equal and not empty, so an added
    # non-edition word such as "Live" is another album.
    core = _core(got)
    if not core or core != _core(want):
        return None
    return MatchKind.EDITION if (set(got) | set(want)) & EDITION_WORDS else None
