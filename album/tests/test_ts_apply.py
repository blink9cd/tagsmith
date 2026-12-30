"""Unit tests for `ts_inspect` and `ts_apply`."""

from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    PRIV,
    SYLT,
    TCON,
    TDAT,
    TDRC,
    TENC,
    TIT2,
    TPE1,
    TXXX,
    TYER,
    USLT,
)

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_fields as tf  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_rules as tru  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as tts  # noqa: E402 - import follows src sys.path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Minimal fake JPEG payload for APIC preservation checks.
_COVER_BYTES = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + bytes(16)


def _ape_mp3gain_tail() -> bytes:
    """Build a valid APEv2 tag holding an `MP3GAIN_MINMAX` item."""
    item_key = b"MP3GAIN_MINMAX\x00"
    item_val = b"000,210"
    body = struct.pack("<II", len(item_val), 0) + item_key + item_val
    footer = struct.pack("<8sIIII8s", b"APETAGEX", 2000, len(body) + 32, 1, 0, bytes(8))
    return body + footer


def _write_mp3(
    path: Path,
    *,
    frames: list[object] | None = None,
    tail: bytes = b"",
    v2_version: int = 3,
    v23_sep: str | None = None,
) -> None:
    """Write a synthetic MP3 to *path* with optional ID3v2 *frames* and *tail* bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_AUDIO_FRAME)
    if frames:
        id3 = ID3()
        for frame in frames:
            id3.add(frame)
        id3.save(path, v2_version=v2_version, v23_sep=v23_sep)
    if tail:
        with path.open("ab") as handle:
            handle.write(tail)


def _before_for(path: Path) -> tr.TrackBefore:
    """Build a `TrackBefore` matching *path*'s current bytes."""
    sliced = tts.slice_mp3(path)
    head_len = sliced.head_end
    tail_len = sliced.file_size - sliced.tail_start
    return tr.TrackBefore(
        file_sha256_before=sliced.file_sha256,
        audio_sha256=sliced.audio_sha256,
        head_len=head_len,
        tail_len=tail_len,
        head_backup="tags/t.id3v2" if head_len else None,
        tail_backup="tags/t.tail" if tail_len else None,
    )


def _rules_fix_all() -> tru.Rules:
    """Rules removing TENC/PRIV/TXXX:Encoder and ripper COMM, folding chars."""
    return tru.parse_rules(
        """
schema = 1

[fields]
keep = ["COMM:eng:MyNotes", "TXXX:CustomKeep"]
remove = ["TENC", "PRIV:*", "TXXX:Encoder"]

[[fields.remove_if]]
key = "COMM"
pattern = "(?i)^ripped by "

[characters]
preset = "keys_only"
keep_values = ["Bj\u00f6rk"]
"""
    )


class InspectTrackTests(unittest.TestCase):
    """Tests for `ts_inspect.inspect_track`."""

    def test_no_id3_header_returns_empty_clean_plan(self) -> None:
        """An MP3 without an ID3v2 header inspects as clean with no findings."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "raw.mp3"
            _write_mp3(mp3)
            plan = ti.inspect_track(mp3, rules)
        self.assertEqual(plan.field_findings, ())
        self.assertEqual(plan.text_checks, ())
        self.assertFalse(plan.needs_change)

    def test_combines_fields_duplicates_and_non_lyrics_text_checks(self) -> None:
        """inspect_track combines field rules, duplicates, and skips lyrics/MP3Gain/removed."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "track.mp3"
            _write_mp3(
                mp3,
                frames=[
                    TIT2(encoding=3, text=["Caf\u00e9 \u2013 H\u2082O"]),
                    TPE1(encoding=3, text=["Bj\u00f6rk"]),
                    TDRC(encoding=3, text=["2024"]),
                    TYER(encoding=3, text=["2024"]),
                    TDAT(encoding=3, text=["0101"]),
                    TCON(encoding=3, text=["Rock", "Pop"]),
                    TENC(encoding=3, text=["LAME \u2019 3.100"]),
                    PRIV(owner="com.example", data=b"raw"),
                    COMM(
                        encoding=3, lang="eng", desc="MyNotes", text=["Don\u2019t stop"]
                    ),
                    COMM(encoding=3, lang="eng", desc="Rip", text=["Ripped by X"]),
                    TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000\u2013210"]),
                    USLT(
                        encoding=3, lang="eng", desc="", text="Caf\u00e9 lyrics\u2019"
                    ),
                    SYLT(
                        encoding=3,
                        lang="eng",
                        format=2,
                        type=1,
                        desc="",
                        text=[("Caf\u00e9", 0)],
                    ),
                    APIC(
                        encoding=3,
                        mime="image/jpeg",
                        type=3,
                        desc="Cover",
                        data=_COVER_BYTES,
                    ),
                ],
                v2_version=4,
            )
            plan = ti.inspect_track(mp3, rules)

        self.assertTrue(plan.needs_change)
        self.assertEqual(
            set(plan.removed_keys),
            {"TENC", "PRIV:com.example", "COMM:eng:Rip"},
        )
        # Duplicate core notices are reported in field_findings, not removed_keys.
        dup_keys = {f.key for f in plan.field_findings if f.duplicate}
        self.assertEqual(
            dup_keys, {"DUPLICATE:TYER", "DUPLICATE:TDAT", "DUPLICATE:TCON"}
        )
        # Text checks cover TIT2 and kept COMM, skipping removed TENC, USLT, SYLT,
        # APIC, TXXX:MP3GAIN_MINMAX, TDRC, and keep_values TPE1 ("Björk").
        checked_keys = {c.frame_key for c in plan.text_checks}
        self.assertEqual(checked_keys, {"TIT2", "COMM:eng:MyNotes"})

    def test_report_only_characters_do_not_mark_needs_change(self) -> None:
        """Report-only character hits are captured in text_checks without needs_change."""
        rules = tru.default_rules()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "report.mp3"
            _write_mp3(mp3, frames=[TIT2(encoding=3, text=["Caf\u00e9"])])
            plan = ti.inspect_track(mp3, rules)
        self.assertEqual(len(plan.text_checks), 1)
        self.assertFalse(plan.text_checks[0].changed)
        self.assertFalse(plan.needs_change)

    def test_malformed_id3_raises_tag_slice_error(self) -> None:
        """Corrupt/unreadable ID3 headers raise TagSliceError instead of MutagenError."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "corrupt.mp3"
            mp3.write_bytes(b"ID3\x03\x00\x00\xff\xff\xff\xff" + _AUDIO_FRAME)
            with self.assertRaises(te.TagSliceError):
                ti.inspect_track(mp3, rules)

    def test_id3v1_tail_does_not_leak_into_id3v2_inspection(self) -> None:
        """ID3v1 tail fields are ignored when inspecting ID3v2 tags."""
        rules = _rules_fix_all()
        v1_tail = (
            b"TAG"
            + b"V1Title".ljust(30, b"\x00")
            + b"V1Artist".ljust(30, b"\x00")
            + bytes(65)
        )
        with tempfile.TemporaryDirectory() as tmp:
            v1_only = Path(tmp) / "v1_only.mp3"
            _write_mp3(v1_only, tail=v1_tail)
            plan_v1 = ti.inspect_track(v1_only, rules)
            self.assertEqual(plan_v1.field_findings, ())
            self.assertEqual(plan_v1.text_checks, ())

            both = Path(tmp) / "both.mp3"
            _write_mp3(both, frames=[TIT2(encoding=3, text=["Plain"])], tail=v1_tail)
            plan_both = ti.inspect_track(both, rules)
            self.assertEqual([f.key for f in plan_both.field_findings], ["TIT2"])


class ApplyTrackTests(unittest.TestCase):
    """Tests for `ts_apply.apply_track`."""

    def test_clean_plan_returns_unchanged_without_rewriting(self) -> None:
        """apply_track on a clean plan returns UNCHANGED and leaves the file untouched."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "clean.mp3"
            _write_mp3(mp3, frames=[TIT2(encoding=3, text=["Plain Title"])])
            raw_before = mp3.read_bytes()
            plan = ti.inspect_track(mp3, rules)
            outcome = ta.apply_track(mp3, plan, _before_for(mp3))
            self.assertEqual(outcome.status, tr.OutcomeStatus.UNCHANGED)
            self.assertEqual(mp3.read_bytes(), raw_before)

    def test_apply_removes_frames_folds_chars_and_protects_hard_frames(self) -> None:
        """apply_track removes matched frames, folds chars, preserves protected & audio."""
        rules = _rules_fix_all()
        ape_tail = _ape_mp3gain_tail()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "dirty.mp3"
            _write_mp3(
                mp3,
                frames=[
                    TIT2(encoding=3, text=["Caf\u00e9 \u2013 H\u2082O"]),
                    TPE1(encoding=3, text=["Bj\u00f6rk"]),
                    TENC(encoding=3, text=["LAME"]),
                    PRIV(owner="com.example", data=b"payload"),
                    TXXX(encoding=3, desc="Encoder", text=["LAME"]),
                    TXXX(
                        encoding=3,
                        desc="CustomKeep",
                        text=["Keep\u2019s"],
                    ),
                    TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000\u2013210"]),
                    COMM(encoding=3, lang="eng", desc="MyNotes", text=["Don\u2019t"]),
                    COMM(encoding=3, lang="eng", desc="Rip", text=["Ripped by Scene"]),
                    USLT(
                        encoding=3, lang="eng", desc="", text="Caf\u00e9\u2019s lyrics"
                    ),
                    SYLT(
                        encoding=3,
                        lang="eng",
                        format=2,
                        type=1,
                        desc="",
                        text=[("Caf\u00e9", 1000)],
                    ),
                    APIC(
                        encoding=3,
                        mime="image/jpeg",
                        type=3,
                        desc="Cover",
                        data=_COVER_BYTES,
                    ),
                ],
                tail=ape_tail,
                v2_version=3,
            )
            before = _before_for(mp3)
            plan = ti.inspect_track(mp3, rules)
            outcome = ta.apply_track(mp3, plan, before)

            self.assertEqual(outcome.status, tr.OutcomeStatus.CHANGED)
            self.assertEqual(
                set(outcome.removed_frames),
                {"TENC", "PRIV:com.example", "TXXX:Encoder", "COMM:eng:Rip"},
            )
            self.assertEqual(
                {(c.frame_key, c.before, c.after) for c in outcome.char_changes},
                {
                    ("TIT2", "Caf\u00e9 \u2013 H\u2082O", "Cafe - H2O"),
                    ("COMM:eng:MyNotes", "Don\u2019t", "Don't"),
                    ("TXXX:CustomKeep", "Keep\u2019s", "Keep's"),
                },
            )

            # Verify tags on disk.
            after_id3 = ID3(mp3)
            self.assertEqual(after_id3.version, (2, 3, 0))
            self.assertEqual(after_id3["TIT2"].text, ["Cafe - H2O"])
            self.assertEqual(after_id3["TPE1"].text, ["Bj\u00f6rk"])
            self.assertEqual(after_id3["COMM:MyNotes:eng"].text, ["Don't"])
            self.assertEqual(after_id3["TXXX:CustomKeep"].text, ["Keep's"])
            self.assertNotIn("TENC", after_id3)
            self.assertNotIn("TXXX:Encoder", after_id3)
            self.assertNotIn("COMM:Rip:eng", after_id3)
            self.assertFalse(any(k.startswith("PRIV:") for k in after_id3))

            # Hard-protected frames untouched.
            self.assertEqual(after_id3["TXXX:MP3GAIN_MINMAX"].text, ["000\u2013210"])
            self.assertEqual(after_id3["USLT::eng"].text, "Caf\u00e9\u2019s lyrics")
            self.assertEqual(after_id3["SYLT::eng"].text, [("Caf\u00e9", 1000)])
            self.assertEqual(after_id3["APIC:Cover"].data, _COVER_BYTES)

            # Audio SHA-256 and APE tail preserved.
            after_slice = tts.slice_mp3(mp3)
            self.assertEqual(after_slice.audio_sha256, before.audio_sha256)
            self.assertEqual(
                after_slice.audio_sha256,
                hashlib.sha256(_AUDIO_FRAME).hexdigest(),
            )
            self.assertEqual(tts.read_tail_bytes(mp3, after_slice), ape_tail)
            # Zero leftover temp files in directory.
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["dirty.mp3"])

    def test_apply_preserves_id3v24_version_and_multi_entry_text(self) -> None:
        """apply_track keeps an ID3v2.4 tag as v2.4 and folds individual list entries."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "v24.mp3"
            _write_mp3(
                mp3,
                frames=[
                    TIT2(encoding=3, text=["Song"]),
                    TENC(encoding=3, text=["LAME"]),
                    TXXX(
                        encoding=3,
                        desc="CustomKeep",
                        text=["Keep\u2019s", "Plain"],
                    ),
                ],
                v2_version=4,
            )
            plan = ti.inspect_track(mp3, rules)
            outcome = ta.apply_track(mp3, plan, _before_for(mp3))
            self.assertEqual(outcome.status, tr.OutcomeStatus.CHANGED)
            after_id3 = ID3(mp3)
            self.assertEqual(after_id3.version, (2, 4, 0))
            self.assertEqual(after_id3["TXXX:CustomKeep"].text, ["Keep's", "Plain"])

    def test_apply_aborts_and_cleans_up_on_audio_corruption(self) -> None:
        """If post-save audio_sha256 differs, raises AudioChangedError and preserves original."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "corrupt_check.mp3"
            _write_mp3(
                mp3,
                frames=[
                    TIT2(encoding=3, text=["Song"]),
                    TENC(encoding=3, text=["LAME"]),
                ],
            )
            original_bytes = mp3.read_bytes()
            before = _before_for(mp3)
            plan = ti.inspect_track(mp3, rules)

            bad_slice = tts.TagSlice(
                head_end=10,
                tail_start=10 + len(_AUDIO_FRAME),
                file_size=10 + len(_AUDIO_FRAME),
                has_id3v2=True,
                has_id3v1=False,
                has_ape=False,
                audio_sha256="0" * 64,
                file_sha256="1" * 64,
            )
            with (
                mock.patch.object(tts, "slice_mp3", return_value=bad_slice),
                self.assertRaises(te.AudioChangedError),
            ):
                ta.apply_track(mp3, plan, before)

            # Original file untouched and temp file cleaned up.
            self.assertEqual(mp3.read_bytes(), original_bytes)
            self.assertEqual(
                [p.name for p in Path(tmp).iterdir()], ["corrupt_check.mp3"]
            )

    def test_apply_stale_plan_returns_unchanged_and_cleans_temp(self) -> None:
        """If planned changes are absent on disk, returns UNCHANGED and cleans temp."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "stale.mp3"
            _write_mp3(mp3, frames=[TIT2(encoding=3, text=["Plain"])])
            original_bytes = mp3.read_bytes()
            before = _before_for(mp3)
            stale_plan = ti.TrackPlan(
                path=mp3,
                field_findings=(
                    tf.FieldFinding(
                        key="TENC",
                        action=tf.FieldAction.REMOVE,
                        sample="LAME",
                    ),
                ),
                text_checks=(),
            )
            outcome = ta.apply_track(mp3, stale_plan, before)
            self.assertEqual(outcome.status, tr.OutcomeStatus.UNCHANGED)
            self.assertEqual(mp3.read_bytes(), original_bytes)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["stale.mp3"])

    def test_apply_unreadable_source_does_not_open_or_leak_temp_file(self) -> None:
        """Missing or non-regular source fails before creating a temp file or leaking an FD."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.mp3"
            folder = root / "dir.mp3"
            folder.mkdir()
            before = tr.TrackBefore(
                file_sha256_before="a" * 64,
                audio_sha256="b" * 64,
                head_len=10,
                tail_len=0,
                head_backup="tags/t.id3v2",
                tail_backup=None,
            )
            for target, exc_type in (
                (missing, FileNotFoundError),
                (folder, OSError),
            ):
                plan = ti.TrackPlan(
                    path=target,
                    field_findings=(
                        tf.FieldFinding(
                            key="TENC",
                            action=tf.FieldAction.REMOVE,
                            sample="LAME",
                        ),
                    ),
                    text_checks=(),
                )
                with (
                    mock.patch.object(ta.os, "open", wraps=ta.os.open) as spy_open,
                    self.assertRaises(exc_type),
                ):
                    ta.apply_track(target, plan, before)
                spy_open.assert_not_called()
            self.assertEqual([p.name for p in root.iterdir()], ["dir.mp3"])

    def test_apply_v23_preserves_multi_value_frames_without_slash_join(self) -> None:
        """ID3v2.3 save uses v23_sep=None so multi-valued frames are not slash-joined."""
        rules = _rules_fix_all()
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "v23_multi.mp3"
            _write_mp3(
                mp3,
                frames=[
                    TCON(encoding=3, text=["Rock", "Pop"]),
                    TENC(encoding=3, text=["LAME"]),
                ],
                v2_version=3,
                v23_sep=None,
            )
            plan = ti.inspect_track(mp3, rules)
            outcome = ta.apply_track(mp3, plan, _before_for(mp3))
            self.assertEqual(outcome.status, tr.OutcomeStatus.CHANGED)
            reloaded = ID3(mp3, translate=False, load_v1=False)
            self.assertEqual(reloaded.version, (2, 3, 0))
            self.assertEqual(reloaded["TCON"].text, ["Rock", "Pop"])

    def test_apply_malformed_id3_raises_tag_slice_error_and_cleans_temp(self) -> None:
        """Corrupt ID3 encountered during apply raises TagSliceError and removes temp."""
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "corrupt.mp3"
            mp3.write_bytes(b"ID3\x03\x00\x00\xff\xff\xff\xff" + _AUDIO_FRAME)
            before = tr.TrackBefore("a" * 64, "b" * 64, 10, 0, "tags/t.id3v2", None)
            plan = ti.TrackPlan(
                path=mp3,
                field_findings=(
                    tf.FieldFinding("TENC", tf.FieldAction.REMOVE, "LAME"),
                ),
                text_checks=(),
            )
            with self.assertRaises(te.TagSliceError):
                ta.apply_track(mp3, plan, before)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["corrupt.mp3"])


if __name__ == "__main__":
    unittest.main()
