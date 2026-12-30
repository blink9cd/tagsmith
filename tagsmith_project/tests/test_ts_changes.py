"""Friendly change lines: every string the album and art halves record, and any other."""

from __future__ import annotations

import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "tagsmith_ts_changes",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_changes")

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import tagsmith_project  # noqa: E402, F401 - puts this folder's src/ on sys.path
import ts_changes as tc  # noqa: E402 - import follows the sys.path bootstrap above


@dataclass(frozen=True)
class Fold:
    """A stand-in for the album tool's `CharChange`, which this library cannot import."""

    frame_key: str
    before: str
    after: str


def _consistency(*changes: str, renamed_to: str | None = None) -> tuple[str, ...]:
    """Format consistency *changes* alone."""
    return tc.format_tag_changes((), (), changes, renamed_to)


#: Text as a tag may hold it, weighted toward what the recorded lines are built from.
_TEXT = st.one_of(
    st.text(),
    st.text(alphabet="'\"\\ ->:→()was\n\t\u200b\ud800xuU0", max_size=20),
)
#: Pieces of recorded lines, joined into near misses of the real formats.
_PIECES = st.lists(
    st.sampled_from(
        ["TIT2", "TYER", "COMM:eng:", "TXXX:a: b", ": ", " -> ", "'a'", '"', "'", "\\"]
        + [
            "removed",
            "(was ",
            ")",
            "renamed to ",
            "a.mp3",
            "; ",
            "ID3v2.3",
            "\\x0",
            "→",
        ]
    ),
    max_size=9,
).map("".join)
_LINES = st.lists(st.one_of(_TEXT, _PIECES), max_size=4)
_FOLDS = st.lists(st.builds(Fold, st.one_of(_TEXT, _PIECES), _TEXT, _TEXT), max_size=3)


class LabelTest(unittest.TestCase):
    """Every mapped frame has its label; anything else keeps its key."""

    def test_the_specified_labels(self) -> None:
        expected = {
            "TIT2": "Title",
            "TPE1": "Artist",
            "TALB": "Album",
            "TPE2": "Album Artist",
            "TCON": "Genre",
            "TDRC": "Year",
            "TYER": "Year",
            "TRCK": "Track",
            "TPOS": "Disc",
            "TCMP": "Compilation",
            "COMM": "Comment",
            "TENC": "Encoded by",
            "TSSE": "Encoder",
            "TCOM": "Composer",
            "TBPM": "BPM",
            "TPUB": "Publisher",
            "TCOP": "Copyright",
            "WOAR": "URL",
            "WXXX": "URL",
        }
        self.assertEqual(dict(tc.FRAME_LABELS), expected)

    def test_removed_frames(self) -> None:
        cases = {
            "TENC": "Removed Encoded by",
            "TXXX:Songs-DB_Custom1": "Removed TXXX:Songs-DB_Custom1",
            "PRIV:www.example.com": "Removed PRIV:www.example.com",
            "TSOP": "Removed TSOP",
            "COMM:eng:": "Removed Comment",
            "COMM:eng:iTunNORM": "Removed Comment (iTunNORM)",
            "COMM:eng:a:b": "Removed Comment (a:b)",
            "COMM": "Removed Comment",
            "WXXX:": "Removed URL",
            "WXXX:shop: page": "Removed URL (shop: page)",
        }
        for key, line in cases.items():
            with self.subTest(key=key):
                self.assertEqual(tc.format_tag_changes((key,), (), ()), (line,))


class TagChangesTest(unittest.TestCase):
    """The album half's recorded changes, in plain English."""

    def test_char_changes_name_the_label_and_both_values(self) -> None:
        folds = (Fold("TIT2", "a", "b"), Fold("COMM:eng:note", 'say "x"', "y -> z"))
        self.assertEqual(
            tc.format_tag_changes((), folds, ()),
            ('Title: "a" → "b"', 'Comment (note): "say "x"" → "y -> z"'),
        )

    def test_frame_updates(self) -> None:
        cases = {
            "TIT2: 'creature' -> 'Creature'": 'Title: "creature" → "Creature"',
            "TSOP: 'a' -> 'b'": 'TSOP: "a" → "b"',
            "TCMP: '' -> '1'": 'Compilation: "" → "1"',
            "TCMP: removed (was '0')": 'Compilation: removed (was "0")',
            "COMM:eng:x: y: 'a' -> 'b'": 'Comment (x: y): "a" → "b"',
            "WXXX:: 'a' -> 'b'": 'URL: "a" → "b"',
        }
        for change, line in cases.items():
            with self.subTest(change=change):
                self.assertEqual(_consistency(change), (line,))

    def test_values_holding_quotes_arrows_and_escapes_are_read_whole(self) -> None:
        values = ("Don't", 'The "Best"', 'it\'s "x"', "a' -> 'b", "back\\slash", "→")
        for before in values:
            for after in values:
                with self.subTest(before=before, after=after):
                    self.assertEqual(
                        _consistency(f"TALB: {before!r} -> {after!r}"),
                        (f'Album: "{before}" → "{after}"',),
                    )

    def test_unprintable_characters_stay_spelled_as_escapes(self) -> None:
        line = 'Title: "a\\u200b\\n" → "\\xa0\\ud800\\U000e0001"'
        before, after = "a\u200b\n", "\xa0\ud800\U000e0001"
        self.assertEqual(_consistency(f"TIT2: {before!r} -> {after!r}"), (line,))
        fold = Fold("TIT2", before, after)
        self.assertEqual(tc.format_tag_changes((), (fold,), ()), (line,))

    def test_a_hex_digit_after_an_escape_is_not_part_of_it(self) -> None:
        """Found by the property test: ``\\x1f0`` is U+001F, then a zero."""
        value = "\x1f0\u200bf"
        self.assertEqual(
            _consistency(f"TIT2: {value!r} -> 'a'"),
            ('Title: "\\x1f0\\u200bf" → "a"',),
        )
        self.assertEqual(_consistency(r"TIT2: '\x410' -> 'a'"), ('Title: "A0" → "a"',))

    def test_tag_version_changes(self) -> None:
        cases = {
            "ID3v2.3 -> ID3v2.4": "ID3v2.3 → ID3v2.4",
            "TDRC: 2001-03-04": "Year: 2001-03-04",
            "TYER: removed": "Year: removed (old TYER frame)",
            "TDAT: removed": "TDAT: removed",
            "TCON: removed duplicate genres": "Genre: removed duplicate genres",
        }
        for change, line in cases.items():
            with self.subTest(change=change):
                self.assertEqual(_consistency(change), (line,))

    def test_other_notices_are_kept(self) -> None:
        for notice in (
            "stripped the ID3v1 tail",
            "stripped the APEv2 tail",
            "kept only MP3GAIN_* and REPLAYGAIN_* APEv2 items",
            "ID3v2.3 tag: upgrade to ID3v2.4",
            "TYER/TDAT consolidate into TDRC 2001",
            "rename to b.mp3 refused: b.mp3 already exists",
            "rename to b.mp3 refused: [Errno 13] no: 'a.mp3' -> 'b.mp3'",
            "renamed to CD1/b.mp3",
        ):
            with self.subTest(notice=notice):
                self.assertEqual(_consistency(notice), (notice,))

    def test_a_rename_is_one_line_naming_the_file(self) -> None:
        self.assertEqual(
            tc.format_tag_changes((), (), (), renamed_to="01 Track.mp3"),
            ("Renamed to 01 Track.mp3",),
        )
        for note in ("renamed to CD1/b.mp3", "rename to CD1/b.mp3"):
            with self.subTest(note=note):
                self.assertEqual(
                    _consistency("TIT2: 'a' -> 'b'", note, renamed_to="CD1/b.mp3"),
                    ('Title: "a" → "b"', "Renamed to b.mp3"),
                )

    def test_a_rename_keeps_its_folder_sync_failure(self) -> None:
        note = "renamed to CD1/b.mp3; folder sync failed: no"
        self.assertEqual(
            _consistency(note, renamed_to="CD1/b.mp3"),
            ("Renamed to b.mp3; folder sync failed: no",),
        )

    def test_order_is_removals_folds_updates_then_the_rename(self) -> None:
        self.assertEqual(
            tc.format_tag_changes(
                ("TENC",),
                (Fold("TIT2", "a", "b"),),
                ("stripped the ID3v1 tail",),
                "c.mp3",
            ),
            (
                "Removed Encoded by",
                'Title: "a" → "b"',
                "stripped the ID3v1 tail",
                "Renamed to c.mp3",
            ),
        )

    @given(before=_TEXT, after=_TEXT)
    def test_a_recorded_update_reads_as_the_same_fold(
        self, before: str, after: str
    ) -> None:
        """The quoted form decodes to exactly the values it was recorded from."""
        fold = Fold("TIT2", before, after)
        self.assertEqual(
            _consistency(f"TIT2: {before!r} -> {after!r}"),
            tc.format_tag_changes((), (fold,), ()),
        )

    @given(
        removed=_LINES,
        folds=_FOLDS,
        changes=_LINES,
        renamed_to=st.none() | _TEXT | _PIECES,
    )
    def test_fuzz_format_tag_changes(
        self,
        removed: list[str],
        folds: list[Fold],
        changes: list[str],
        renamed_to: str | None,
    ) -> None:
        """Any input formats, one printable line per change, without raising."""
        lines = tc.format_tag_changes(removed, folds, changes, renamed_to)
        self.assertTrue(all(line.isprintable() for line in lines))
        fixed = len(removed) + len(folds) + len(changes)
        self.assertIn(len(lines) - fixed, (0, 1))


class ArtChangesTest(unittest.TestCase):
    """The art half's recorded changes, in plain English."""

    def test_each_art_change(self) -> None:
        self.assertEqual(
            tc.format_art_changes(
                (
                    "removed 2 extra picture(s)",
                    "metadata stripped",
                    "cover replaced",
                    "cover added",
                    "something new",
                )
            ),
            (
                "removed 2 extra cover(s)",
                "cover metadata stripped",
                "cover replaced",
                "cover added",
                "something new",
            ),
        )

    @given(changes=_LINES)
    def test_fuzz_format_art_changes(self, changes: list[str]) -> None:
        """Any input formats to one printable line per change."""
        lines = tc.format_art_changes(changes)
        self.assertEqual(len(lines), len(changes))
        self.assertTrue(all(line.isprintable() for line in lines))


class OffSquareTest(unittest.TestCase):
    """The squareness percent, half up, in exact integers."""

    def test_square_and_invalid_sizes_have_none(self) -> None:
        for size in ((1000, 1000), (0, 0), (0, 5), (5, 0), (-1, 5), (5, -1)):
            with self.subTest(size=size):
                self.assertIsNone(tc.format_off_square(*size))

    def test_percent_rounds_half_up_in_either_orientation(self) -> None:
        cases = {
            (7200, 7278): "1%",
            (1000, 1002): "<1%",
            (100000, 100499): "<1%",
            (1000, 1005): "1%",  # exactly 0.5%
            (1000, 1014): "1%",
            (1000, 1015): "2%",  # exactly 1.5%
            (1000, 1025): "3%",  # exactly 2.5%: half to even would print 2%
            (1000, 1500): "50%",
            (1, 3): "200%",
        }
        for (width, height), text in cases.items():
            with self.subTest(width=width, height=height):
                self.assertEqual(tc.format_off_square(width, height), text)
                self.assertEqual(tc.format_off_square(height, width), text)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
