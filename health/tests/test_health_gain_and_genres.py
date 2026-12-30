"""Tests for health MP3Gain undo history, genre rewrites, and action counts."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from mutagen.apev2 import APEv2
from mutagen.id3 import ID3, TCON, TIT2

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import th_action as ta  # noqa: E402 - import follows src bootstrap
import th_gain as tg  # noqa: E402 - import follows src bootstrap
import th_genres as tge  # noqa: E402 - import follows src bootstrap
import th_genres_io as tgio  # noqa: E402 - import follows src bootstrap
import ts_rules  # noqa: E402 - import follows src bootstrap
from ts_health_rules import GenreRules  # noqa: E402 - import follows src bootstrap

#: Minimal valid MPEG1 Layer3 silent frame: 128 kbps, 44.1 kHz (417 bytes).
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _write_mp3(
    path: Path,
    *,
    ape: dict[str, str] | None = None,
    genre: str | None = None,
    v2_version: int = 4,
) -> Path:
    """Write a minimal MP3 at *path* with optional APEv2 and ID3 TCON tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME * 4)
    if genre is not None:
        tags = ID3()
        tags.add(TIT2(encoding=3, text=[path.stem]))
        tags.add(TCON(encoding=3, text=[genre]))
        tags.save(path, v2_version=v2_version)
    if ape is not None:
        ape_tags = APEv2()
        for key, value in ape.items():
            ape_tags[key] = value
        ape_tags.save(path)
    return path


class TestGainUndoHistory(unittest.TestCase):
    """MP3GAIN_UNDO sign semantics and refusal to overwrite a pending gain run."""

    def test_undo_prior_history_uses_mp3gain_inverse_offset_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            # Track previously had -4 steps applied, so MP3GAIN_UNDO = +004,+004,N.
            t1 = _write_mp3(
                album / "01.mp3",
                ape={
                    "MP3GAIN_UNDO": "+004,+004,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-3.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.40",
                },
            )
            undo_calls: list[list[str]] = []

            def apply_runner(
                _args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                # Real mp3gain.c: undo_after = undo_before - applied_steps.
                # Applying +5 steps turns +004 into 4 - 5 = -1 (-001,-001,N).
                tags = APEv2(t1)
                tags["MP3GAIN_UNDO"] = "-001,-001,N"
                tags["REPLAYGAIN_ALBUM_GAIN"] = "-10.00 dB"
                tags.save(t1)
                return 0, b"", b""

            applied = tg.apply_album_gain(
                album,
                [t1],
                target_db=99.0,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=apply_runner,
            )
            self.assertEqual(applied.status, "changed")

            def undo_runner(
                args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                undo_calls.append(list(args))
                # Applying delta from -g updates undo_after = -1 - delta = +4.
                delta = int(args[2])
                tags = APEv2(t1)
                restored = -1 - delta
                tags["MP3GAIN_UNDO"] = f"{restored:+04d},{restored:+04d},N"
                tags.save(t1)
                return 0, b"", b""

            undone = tg.undo_album_gain(
                album,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=undo_runner,
            )
            self.assertEqual(undone.status, "undone")
            self.assertEqual(undo_calls, [["/fake/mp3gain", "-g", "-5", str(t1)]])
            self.assertEqual(str(APEv2(t1)["MP3GAIN_UNDO"]), "+004,+004,N")

    def test_apply_refuses_to_overwrite_existing_pending_gain_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(
                album / "01.mp3",
                ape={
                    "MP3GAIN_UNDO": "+002,+002,N",
                    "REPLAYGAIN_ALBUM_GAIN": "-5.00 dB",
                    "REPLAYGAIN_ALBUM_PEAK": "0.50",
                },
            )
            marker = album / ".tagsmith-health" / "gain" / "pending.json"
            marker.parent.mkdir(parents=True, exist_ok=True)
            original_payload = {
                "pending": True,
                "target_db": 95.0,
                "tracks": ["01.mp3"],
                "prior_undo": {"01.mp3": "+000,+000,N"},
            }
            marker.write_bytes(json.dumps(original_payload).encode("utf-8"))

            called = False

            def fail_runner(
                _args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                nonlocal called
                called = True
                return 0, b"", b""

            res = tg.apply_album_gain(
                album,
                [t1],
                target_db=99.0,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fail_runner,
            )
            self.assertEqual(res.status, "error")
            self.assertIn("undo", (res.detail or "").lower())
            self.assertFalse(called)
            # Original marker must remain intact.
            self.assertEqual(json.loads(marker.read_text("utf-8")), original_payload)

            # Corrupt existing marker is also refused rather than overwritten.
            marker.write_bytes(b"{not-json")
            res_corrupt = tg.apply_album_gain(
                album,
                [t1],
                target_db=99.0,
                which=lambda _: "/fake/mp3gain",
                run_mp3gain=fail_runner,
            )
            self.assertEqual(res_corrupt.status, "error")
            self.assertIn("corrupt", (res_corrupt.detail or "").lower())
            self.assertFalse(called)


class TestGenresRewriteEdges(unittest.TestCase):
    """Consistent ID3 parsing flags, no-op rewrite guard, and unchanged status."""

    def test_scan_and_rewrite_match_id3v23_numeric_genre_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", genre="(17)", v2_version=3)
            # Scan and rewrite must see the same raw TCON text when translate=False.
            self.assertEqual(tge._read_tcon_values(t1), ["(17)"])
            # Mapping "Rock" (translated) does not falsely match "(17)" during scan.
            report = tge.scan_genres(
                [(album, (t1,))], GenreRules(mapping={"Rock": "Alt Rock"})
            )
            self.assertEqual(report.mappable_tracks, 0)
            # ID3v1-only track falls back to load_v1=True cleanly in scan too.
            v1_only = album / "v1.mp3"
            v1_only.write_bytes(_FRAME * 4 + b"TAG" + b"\x00" * 124 + bytes([17]))
            self.assertEqual(tge._read_tcon_values(v1_only), ["17"])

    def test_rewrite_tcon_atomic_returns_none_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", genre="Rock")
            before_bytes = t1.read_bytes()
            result = tgio.rewrite_tcon_atomic(t1, {"Pop": "Indie Pop"})
            self.assertIsNone(result)
            self.assertEqual(t1.read_bytes(), before_bytes)

    def test_apply_album_genres_returns_unchanged_when_rewrite_returns_none(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", genre="Punk-Pop")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            with mock.patch.object(tge, "_rewrite_tcon", return_value=None):
                res = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(res.status, "unchanged")
            self.assertEqual(res.changed_tracks, ())
            self.assertEqual(res.unchanged_count, 1)


class TestActionDeduplicatesUnchanged(unittest.TestCase):
    """Multi-check runs do not count a track as both changed and unchanged."""

    def test_multi_check_apply_excludes_changed_tracks_from_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3(album / "01.mp3", genre="Rock")
            t2 = _write_mp3(album / "02.mp3", genre="Rock")
            rules = ts_rules.default_rules()

            def apply_gain(
                _args: Sequence[str], _timeout: float
            ) -> tuple[int, bytes, bytes]:
                for track in (t1, t2):
                    ape = APEv2()
                    ape["MP3GAIN_UNDO"] = "+000,+000,N"
                    ape["REPLAYGAIN_ALBUM_GAIN"] = "-10.00 dB"
                    ape["REPLAYGAIN_ALBUM_PEAK"] = "0.50"
                    ape.save(track)
                return 0, b"", b""

            summary = ta.execute_actions(
                mode="apply",
                target=album,
                is_library=False,
                checks=("gain", "genres"),
                dry_run=False,
                progress_lines=False,
                changed_list=None,
                album_tracks=[(album, (t1, t2))],
                initial_errors=(),
                rules=rules,
                which=lambda _: "/fake/mp3gain",
                run_command=apply_gain,
                acquire_lock=lambda _p: mock.MagicMock(),
                notice=lambda _s: None,
            )
            # Both tracks changed by gain and untouched by genres -> 2 changed, 0 unchanged.
            self.assertEqual(summary.changed_count, 2)
            self.assertEqual(summary.unchanged_count, 0)


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
