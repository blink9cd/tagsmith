"""Unit tests for `ts_fields`: canonical frame keys, protection, and evaluation.

Covers `PROTECTED_FRAMES`, `is_protected_key`, `canonical_frame_key`,
`frame_sample_text`, `evaluate_fields` (precedence, globs, `COMM` shorthand,
`remove_if`, protected-frame override of `TXXX:*`, optional removal of
`TCOM`/`TIT1`), and `detect_duplicate_core`. The ReplayGain half of the gain-frame
protection is in `test_ts_gain_protection`.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from mutagen.id3 import (
    APIC,
    COMM,
    GEOB,
    ID3,
    PRIV,
    SYLT,
    TALB,
    TCMP,
    TCOM,
    TCON,
    TDAT,
    TDRC,
    TENC,
    TIT1,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TSO2,
    TSOA,
    TSOP,
    TSOT,
    TSSE,
    TXXX,
    TYER,
    UFID,
    USLT,
    WCOM,
    WXXX,
)

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ts_fields as tf  # noqa: E402 - import follows ts_located bootstrap
import ts_rules as tr  # noqa: E402 - import follows ts_located bootstrap


class ProtectedFramesTest(unittest.TestCase):
    """Hard-protected frame set and `is_protected_key` classification."""

    def test_protected_frames_contains_exact_spec_set(self) -> None:
        expected = {
            "TIT2",
            "TPE1",
            "TPE2",
            "TALB",
            "TRCK",
            "TPOS",
            "TDRC",
            "TYER",
            "TDAT",
            "TCON",
            "TCMP",
            "TSOA",
            "TSOP",
            "TSO2",
            "TSOT",
            "USLT",
            "SYLT",
            "APIC",
        }
        self.assertEqual(tf.PROTECTED_FRAMES, expected)

    def test_is_protected_key_matches_protected_and_mp3gain_variants(self) -> None:
        for key in (
            "TIT2",
            "tit2",
            "TCMP",
            "TSOA",
            "USLT",
            "USLT:eng:",
            "SYLT",
            "APIC",
            "APIC:Cover",
            "TXXX:MP3GAIN_MINMAX",
            "TXXX:mp3gain_undo",
            "TXXX:MP3GAIN_*",
            "MP3GAIN_MINMAX",
            "APE:MP3GAIN_UNDO",
            "*",
            "TIT*",
        ):
            with self.subTest(key=key):
                self.assertTrue(tf.is_protected_key(key))

    def test_is_protected_key_allows_non_protected_and_txxx_glob(self) -> None:
        for key in (
            "TENC",
            "TSSE",
            "TCOM",
            "TIT1",
            "COMM",
            "COMM:eng:Notes",
            "PRIV:*",
            "PRIV:http://example.com",
            "TXXX:*",
            "TXXX:Encoder",
            "WCOM",
            "W*",
        ):
            with self.subTest(key=key):
                self.assertFalse(tf.is_protected_key(key))


class CanonicalKeyAndSampleTest(unittest.TestCase):
    """`canonical_frame_key` and `frame_sample_text` across mutagen frame types."""

    def test_canonical_frame_keys(self) -> None:
        cases = (
            ("TENC", TENC(encoding=3, text=["LAME"]), "TENC"),
            (
                "TXXX:Encoder",
                TXXX(encoding=3, desc="Encoder", text=["LAME"]),
                "TXXX:Encoder",
            ),
            (
                "COMM:MyNotes:eng",
                COMM(encoding=3, lang="eng", desc="MyNotes", text=["hi"]),
                "COMM:eng:MyNotes",
            ),
            (
                "PRIV:http://example.com:\x01",
                PRIV(owner="http://example.com", data=b"\x01\x02"),
                "PRIV:http://example.com",
            ),
            (
                "WXXX:Site",
                WXXX(encoding=3, desc="Site", url="https://example.com"),
                "WXXX:Site",
            ),
            (
                "UFID:http://musicbrainz.org",
                UFID(owner="http://musicbrainz.org", data=b"abc"),
                "UFID:http://musicbrainz.org",
            ),
            (
                "GEOB:Blob",
                GEOB(
                    encoding=3,
                    mime="application/octet-stream",
                    filename="a",
                    desc="Blob",
                    data=b"x",
                ),
                "GEOB:Blob",
            ),
            ("CUSTOM:sub", SimpleNamespace(), "CUSTOM"),
        )
        for frame_id, frame, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(tf.canonical_frame_key(frame_id, frame), expected)

    def test_frame_sample_text_for_text_url_binary_and_unknown(self) -> None:
        self.assertEqual(
            tf.frame_sample_text(TENC(encoding=3, text=["A", "B"])),
            "A; B",
        )
        self.assertEqual(
            tf.frame_sample_text(USLT(encoding=3, lang="eng", desc="", text="la la")),
            "la la",
        )
        self.assertEqual(
            tf.frame_sample_text(SimpleNamespace(text=42)),
            "42",
        )
        self.assertEqual(
            tf.frame_sample_text(WCOM(url="https://example.com")),
            "https://example.com",
        )
        self.assertEqual(
            tf.frame_sample_text(PRIV(owner="o", data=b"\x01\x02\x03")),
            "<3 bytes>",
        )
        self.assertEqual(tf.frame_sample_text(SimpleNamespace()), "")


class EvaluateFieldsTest(unittest.TestCase):
    """`evaluate_fields` precedence, globs, `COMM` shorthand, and protected override."""

    def test_keep_beats_remove_and_remove_if(self) -> None:
        rules = tr.parse_rules(
            """
schema = 1
[fields]
keep = ["COMM:eng:MyNotes", "TENC"]
remove = ["TENC", "TSSE", "PRIV:*"]

[[fields.remove_if]]
key = "COMM"
pattern = "(?i)^ripped by "
"""
        )
        tag = ID3()
        tag.add(TENC(encoding=3, text=["LAME"]))
        tag.add(TSSE(encoding=3, text=["Lavf"]))
        tag.add(PRIV(owner="http://example.com", data=b"12"))
        tag.add(COMM(encoding=3, lang="eng", desc="MyNotes", text=["Ripped by me"]))
        tag.add(COMM(encoding=3, lang="eng", desc="", text=["Ripped by someone"]))
        tag.add(COMM(encoding=3, lang="eng", desc="Other", text=["Normal note"]))
        tag.add(WCOM(url="https://example.com"))

        findings = {f.key: f for f in tf.evaluate_fields(tag, rules)}
        self.assertEqual(findings["TENC"].action, tf.FieldAction.KEEP)
        self.assertEqual(findings["TSSE"].action, tf.FieldAction.REMOVE)
        self.assertEqual(
            findings["PRIV:http://example.com"].action, tf.FieldAction.REMOVE
        )
        self.assertEqual(findings["COMM:eng:MyNotes"].action, tf.FieldAction.KEEP)
        self.assertEqual(findings["COMM:eng:"].action, tf.FieldAction.REMOVE_IF)
        self.assertEqual(findings["COMM:eng:Other"].action, tf.FieldAction.UNRULED)
        self.assertEqual(findings["WCOM"].action, tf.FieldAction.UNRULED)

    def test_txxx_glob_never_strips_mp3gain_frames(self) -> None:
        rules = tr.parse_rules('schema = 1\n[fields]\nremove = ["TXXX:*"]\n')
        tag = ID3()
        tag.add(TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000,210"]))
        tag.add(TXXX(encoding=3, desc="mp3gain_undo", text=["+003,+003,N"]))
        tag.add(TXXX(encoding=3, desc="Encoder", text=["LAME"]))

        findings = {f.key: f for f in tf.evaluate_fields(tag, rules)}
        self.assertEqual(
            findings["TXXX:MP3GAIN_MINMAX"].action, tf.FieldAction.PROTECTED
        )
        self.assertEqual(findings["TXXX:mp3gain_undo"].action, tf.FieldAction.PROTECTED)
        self.assertEqual(findings["TXXX:Encoder"].action, tf.FieldAction.REMOVE)

    def test_tcom_tit1_unruled_by_default_and_removable_by_rule(self) -> None:
        tag = ID3()
        tag.add(TCOM(encoding=3, text=["Composer"]))
        tag.add(TIT1(encoding=3, text=["Grouping"]))

        default_findings = {
            f.key: f for f in tf.evaluate_fields(tag, tr.default_rules())
        }
        self.assertEqual(default_findings["TCOM"].action, tf.FieldAction.UNRULED)
        self.assertEqual(default_findings["TIT1"].action, tf.FieldAction.UNRULED)

        explicit = tr.parse_rules('schema = 1\n[fields]\nremove = ["TCOM", "TIT1"]\n')
        explicit_findings = {f.key: f for f in tf.evaluate_fields(tag, explicit)}
        self.assertEqual(explicit_findings["TCOM"].action, tf.FieldAction.REMOVE)
        self.assertEqual(explicit_findings["TIT1"].action, tf.FieldAction.REMOVE)

    def test_all_hard_protected_frames_report_protected(self) -> None:
        tag = ID3()
        for frame in (
            TIT2(encoding=3, text=["Title"]),
            TPE1(encoding=3, text=["Artist"]),
            TPE2(encoding=3, text=["Album Artist"]),
            TALB(encoding=3, text=["Album"]),
            TRCK(encoding=3, text=["1/10"]),
            TPOS(encoding=3, text=["1/1"]),
            TDRC(encoding=3, text=["2024"]),
            TCON(encoding=3, text=["Rock"]),
            TCMP(encoding=3, text=["1"]),
            TSOA(encoding=3, text=["Album"]),
            TSOP(encoding=3, text=["Artist"]),
            TSO2(encoding=3, text=["Album Artist"]),
            TSOT(encoding=3, text=["Title"]),
            USLT(encoding=3, lang="eng", desc="", text="words"),
            SYLT(encoding=3, lang="eng", format=2, type=1, desc="", text=[("hi", 0)]),
            APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=b"\xff\xd8"),
        ):
            tag.add(frame)

        findings = tf.evaluate_fields(tag, tr.default_rules())
        self.assertTrue(all(f.action is tf.FieldAction.PROTECTED for f in findings))
        self.assertTrue(all(not f.duplicate for f in findings))

    def test_musicbrainz_frames_kept_by_default_rules(self) -> None:
        tag = ID3()
        tag.add(UFID(owner="http://musicbrainz.org", data=b"mbid-123"))
        tag.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=["album-uuid"]))
        tag.add(TXXX(encoding=3, desc="MusicBrainz Artist Id", text=["artist-uuid"]))

        findings = {f.key: f for f in tf.evaluate_fields(tag, tr.default_rules())}
        self.assertEqual(
            findings["UFID:http://musicbrainz.org"].action, tf.FieldAction.KEEP
        )
        self.assertEqual(
            findings["TXXX:MusicBrainz Album Id"].action, tf.FieldAction.KEEP
        )
        self.assertEqual(
            findings["TXXX:MusicBrainz Artist Id"].action, tf.FieldAction.KEEP
        )

    def test_picard_mbids_kept_by_default_unless_explicitly_removed(self) -> None:
        expected_keys = frozenset(
            {
                "UFID:http://musicbrainz.org",
                "TXXX:MusicBrainz Album Id",
                "TXXX:MusicBrainz Artist Id",
                "TXXX:MusicBrainz Album Artist Id",
                "TXXX:MusicBrainz Release Group Id",
                "TXXX:MusicBrainz Release Track Id",
            }
        )
        self.assertEqual(tf.PICARD_MBID_KEYS, expected_keys)

        tag = ID3()
        tag.add(UFID(owner="http://musicbrainz.org", data=b"mbid-123"))
        for key in sorted(expected_keys):
            if key.startswith("TXXX:"):
                desc = key.removeprefix("TXXX:")
                tag.add(TXXX(encoding=3, desc=desc, text=["uuid-value"]))

        empty_findings = {
            f.key: f for f in tf.evaluate_fields(tag, tr.parse_rules("schema = 1\n"))
        }
        for key in expected_keys:
            with self.subTest(mode="default", key=key):
                self.assertFalse(tf.is_protected_key(key))
                self.assertEqual(empty_findings[key].action, tf.FieldAction.KEEP)

        remove_list = ", ".join(f'"{key}"' for key in sorted(expected_keys))
        removing = tr.parse_rules(f"schema = 1\n[fields]\nremove = [{remove_list}]\n")
        removed_findings = {f.key: f for f in tf.evaluate_fields(tag, removing)}
        for key in expected_keys:
            with self.subTest(mode="remove", key=key):
                self.assertEqual(removed_findings[key].action, tf.FieldAction.REMOVE)


class DuplicateCoreTest(unittest.TestCase):
    """`detect_duplicate_core` reports duplicate date and genre frames."""

    def test_duplicate_tdrc_tyer_tdat_and_tcon(self) -> None:
        tag = ID3()
        tag.add(TDRC(encoding=3, text=["2020"]))
        tag.add(TYER(encoding=3, text=["2020"]))
        tag.add(TDAT(encoding=3, text=["0101"]))
        tag.add(TCON(encoding=3, text=["Rock", "Alternative"]))

        dups = tf.detect_duplicate_core(tag)
        by_key = {f.key: f for f in dups}
        self.assertEqual(
            set(by_key), {"DUPLICATE:TYER", "DUPLICATE:TDAT", "DUPLICATE:TCON"}
        )
        for finding in dups:
            self.assertTrue(finding.duplicate)
            self.assertEqual(finding.action, tf.FieldAction.PROTECTED)

        # evaluate_fields includes duplicate notices too.
        all_findings = tf.evaluate_fields(tag, tr.default_rules())
        dup_keys = {f.key for f in all_findings if f.duplicate}
        self.assertEqual(
            dup_keys, {"DUPLICATE:TYER", "DUPLICATE:TDAT", "DUPLICATE:TCON"}
        )

    def test_no_duplicates_when_single_date_and_genre(self) -> None:
        tag = ID3()
        tag.add(TDRC(encoding=3, text=["2020"]))
        tag.add(TCON(encoding=3, text=["Rock"]))
        self.assertEqual(tf.detect_duplicate_core(tag), ())


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
