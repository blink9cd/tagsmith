"""Tests for the hard-protected gain frames: MP3Gain's and ReplayGain's alike.

ReplayGain values (`TXXX:REPLAYGAIN_*` from foobar2000, rsgain or beets, and APEv2
`REPLAYGAIN_*` items from MP3Gain) are measured from the audio and costly to
regenerate, so they get the same protection as `MP3GAIN_*`: `ts_rules` refuses a
rule naming them, `ts_fields.evaluate_fields` marks them protected under a broad
`TXXX:*` glob, and `ts_inspect` leaves their values out of the character scan.
Regression tests: before the fix a `TXXX:*` remove rule deleted them.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from mutagen.id3 import ID3, TIT2, TXXX

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_fields as tf  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_rules as tr  # noqa: E402 - import follows src sys.path bootstrap

#: ReplayGain keys in every spelling a rule or frame may carry them.
_REPLAYGAIN_KEYS = (
    "TXXX:REPLAYGAIN_TRACK_GAIN",
    "TXXX:replaygain_album_peak",
    "TXXX:REPLAYGAIN_*",
    "REPLAYGAIN_TRACK_PEAK",
    "APE:REPLAYGAIN_ALBUM_GAIN",
    "ape:replaygain_track_gain",
)
#: Broad remove rules that load (they name no protected key) yet match gain frames.
_BROAD_REMOVE_RULES = ("TXXX:*", "TXXX:REPLAY*", "TXXX:MP3*")


def _gain_tag() -> ID3:
    """Build a tag holding ReplayGain, MP3Gain and one unprotected TXXX frame."""
    tag = ID3()
    tag.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=["-4.50 dB"]))
    tag.add(TXXX(encoding=3, desc="replaygain_album_peak", text=["0.988"]))
    tag.add(TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000,210"]))
    tag.add(TXXX(encoding=3, desc="Encoder", text=["LAME"]))
    return tag


class ProtectedKeyTest(unittest.TestCase):
    """`is_protected_key` covers ReplayGain keys as it covers MP3Gain keys."""

    def test_replaygain_keys_are_protected_in_any_case(self) -> None:
        for key in _REPLAYGAIN_KEYS:
            with self.subTest(key=key):
                self.assertTrue(tf.is_protected_key(key))

    def test_near_miss_keys_stay_unprotected(self) -> None:
        for key in ("TXXX:REPLAYGAIN", "TXXX:REPLAY*", "REPLAYGAINX", "TXXX:*"):
            with self.subTest(key=key):
                self.assertFalse(tf.is_protected_key(key))


class RuleLoadingTest(unittest.TestCase):
    """A rule naming a ReplayGain key is refused, as one naming MP3Gain is."""

    def test_replaygain_in_remove_raises_config_error(self) -> None:
        for key in _REPLAYGAIN_KEYS:
            with self.subTest(key=key):
                text = f'schema = 1\n[fields]\nremove = ["{key}"]\n'
                with self.assertRaises(te.ConfigError):
                    tr.parse_rules(text)

    def test_replaygain_in_remove_if_raises_config_error(self) -> None:
        text = (
            "schema = 1\n[[fields.remove_if]]\n"
            'key = "TXXX:REPLAYGAIN_TRACK_GAIN"\npattern = "."\n'
        )
        with self.assertRaises(te.ConfigError):
            tr.parse_rules(text)


class EvaluateFieldsTest(unittest.TestCase):
    """Broad globs never strip a gain frame, yet still remove other TXXX frames."""

    def test_broad_remove_rules_leave_gain_frames_protected(self) -> None:
        for rule in _BROAD_REMOVE_RULES:
            with self.subTest(rule=rule):
                rules = tr.parse_rules(
                    f'schema = 1\n[fields]\nremove = ["{rule}", "TXXX:Encoder"]\n'
                )
                findings = {f.key: f for f in tf.evaluate_fields(_gain_tag(), rules)}
                for key in (
                    "TXXX:REPLAYGAIN_TRACK_GAIN",
                    "TXXX:replaygain_album_peak",
                    "TXXX:MP3GAIN_MINMAX",
                ):
                    self.assertEqual(findings[key].action, tf.FieldAction.PROTECTED)
                self.assertEqual(findings["TXXX:Encoder"].action, tf.FieldAction.REMOVE)

    def test_replaygain_frames_report_protected_under_default_rules(self) -> None:
        findings = {
            f.key: f for f in tf.evaluate_fields(_gain_tag(), tr.default_rules())
        }
        self.assertEqual(
            findings["TXXX:REPLAYGAIN_TRACK_GAIN"].action, tf.FieldAction.PROTECTED
        )
        self.assertEqual(findings["TXXX:Encoder"].action, tf.FieldAction.UNRULED)


class InspectExclusionTest(unittest.TestCase):
    """`ts_inspect` keeps gain frames out of removal and the character scan."""

    def test_gain_frames_are_not_inspectable_text(self) -> None:
        frame = TXXX(encoding=3, desc="x", text=["-4.50 dB"])
        for key in (
            "TXXX:REPLAYGAIN_TRACK_GAIN",
            "TXXX:replaygain_album_peak",
            "TXXX:MP3GAIN_MINMAX",
        ):
            with self.subTest(key=key):
                self.assertFalse(ti.is_inspectable_text_frame(key, frame))
        self.assertTrue(ti.is_inspectable_text_frame("TXXX:Encoder", frame))

    def test_inspect_track_keeps_and_skips_replaygain_frames(self) -> None:
        rules = tr.parse_rules(
            'schema = 1\n[fields]\nremove = ["TXXX:*"]\n'
            '[characters]\npreset = "keys_only"\ndashes_ellipsis = "fix"\n'
        )
        tag = _gain_tag()
        # A dash the fold would change proves the scan skips the frame entirely.
        tag.add(TXXX(encoding=3, desc="REPLAYGAIN_ALBUM_GAIN", text=["–4.50 dB"]))
        tag.add(TIT2(encoding=3, text=["Song – Live"]))
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = fx.write_mp3(Path(tmp) / "track.mp3")
            tag.save(mp3, v2_version=4)
            plan = ti.inspect_track(mp3, rules)
        self.assertEqual(plan.removed_keys, ("TXXX:Encoder",))
        self.assertEqual([check.frame_key for check in plan.changed_checks], ["TIT2"])


if __name__ == "__main__":
    unittest.main()
