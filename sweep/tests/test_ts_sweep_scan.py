"""Unit tests for library-wide read-only scan aggregation (`ts_sweep_scan`)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mutagen.id3 import COMM, ID3, PRIV, TALB, TCON, TDRC, TENC, TIT2, TPE1, TRCK, TXXX

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_SRC = _SWEEP_ROOT.parent / "album" / "src"
for _entry in (str(_SWEEP_ROOT / "src"), str(_ALBUM_SRC)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import ts_sweep_located  # noqa: E402, F401 - puts album and shared libraries on sys.path
import ts_rules  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_consistency  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_scan  # noqa: E402 - follows sys.path bootstrap

#: Minimal valid MPEG audio frame payload for synthetic MP3 test fixtures.
_MINIMAL_MP3_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413


def _write_mp3(path: Path, frames: list[object] | None = None) -> None:
    """Write a synthetic MP3 at *path* with optional ID3v2 *frames*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_MINIMAL_MP3_AUDIO)
    if frames:
        id3 = ID3()
        for frame in frames:
            id3.add(frame)
        id3.save(path)


class SweepScanTest(unittest.TestCase):
    """Verify multi-album read-only scan aggregation and clean-album detection."""

    def test_scan_aggregates_fields_chars_and_creates_no_run_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album_a = library / "ArtistA" / "AlbumOne"
            album_b = library / "ArtistB" / "AlbumTwo"
            _write_mp3(
                album_a / "01.mp3",
                [
                    TIT2(encoding=3, text=["Caf\u00e9 \u2018Live\u2019 \u2603"]),
                    TENC(encoding=3, text=["Encoder One"]),
                    COMM(encoding=3, lang="eng", desc="", text=["ripped by test"]),
                ],
            )
            _write_mp3(
                album_b / "01.mp3",
                [
                    TIT2(encoding=3, text=["H\u2082O \u2013 Part\u00a01"]),
                    TENC(encoding=3, text=["Encoder Two"]),
                    PRIV(owner="com.example", data=b"abc"),
                ],
            )
            _write_mp3(album_b / "02.mp3", [TIT2(encoding=3, text=["Plain Track"])])

            rules = ts_rules.parse_rules(
                "schema = 1\n"
                "[fields]\n"
                'remove = ["TENC", "PRIV:*"]\n'
                "[[fields.remove_if]]\n"
                'key = "COMM"\n'
                'pattern = "(?i)^ripped by "\n'
                "[characters]\n"
                'preset = "keys_only"\n'
            )
            notices: list[str] = []
            report = ts_sweep_scan.scan_library(library, rules, notice=notices.append)

            self.assertEqual(report.albums_scanned, 2)
            self.assertEqual(report.albums_dirty, 2)
            self.assertEqual(report.albums_skipped, 0)
            self.assertEqual(report.tracks_scanned, 3)
            self.assertEqual(report.tracks_dirty, 2)
            self.assertEqual(report.errors, ())

            # Read-only guarantee: no .tagsmith/ folder or lock created anywhere.
            self.assertFalse((album_a / ".tagsmith").exists())
            self.assertFalse((album_b / ".tagsmith").exists())

            fields_by_key = {item.key: item for item in report.fields}
            self.assertNotIn("TIT2", fields_by_key)
            self.assertIn("TENC", fields_by_key)
            self.assertEqual(fields_by_key["TENC"].track_count, 2)
            self.assertEqual(fields_by_key["TENC"].album_count, 2)
            self.assertEqual(fields_by_key["TENC"].action, "remove")
            self.assertEqual(
                fields_by_key["TENC"].samples, ("Encoder One", "Encoder Two")
            )
            self.assertIn("PRIV:com.example", fields_by_key)
            self.assertIn("COMM:eng:", fields_by_key)
            self.assertEqual(fields_by_key["COMM:eng:"].action, "remove_if")

            chars_by_kind = {item.kind: item for item in report.characters}
            self.assertIn("accents", chars_by_kind)
            self.assertIn("curly-quotes", chars_by_kind)
            self.assertIn("compatibility", chars_by_kind)
            self.assertIn("dashes-ellipsis", chars_by_kind)
            self.assertIn("invisible", chars_by_kind)
            self.assertIn("unmappable", chars_by_kind)
            self.assertEqual(chars_by_kind["unmappable"].action, "report")
            self.assertTrue(chars_by_kind["accents"].examples)

            text = ts_sweep_scan.format_library_scan_text(report, prog="sweep.py")
            self.assertIn("Non-standard fields:", text)
            self.assertIn("Untypable characters:", text)
            self.assertIn("TENC", text)
            self.assertIn("unmappable", text)

            payload = json.loads(ts_sweep_scan.format_library_scan_json(report))
            self.assertEqual(payload["mode"], "scan")
            self.assertEqual(payload["albums_scanned"], 2)
            self.assertEqual(payload["tracks_dirty"], 2)

    def test_scan_caps_samples_and_char_examples_and_skips_symlinked_album(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            outside = Path(tmp) / "outside"
            _write_mp3(outside / "01.mp3", [TENC(encoding=3, text=["Outside"])])
            titles = ["\u00e9", "\u00e9", "\u00fc", "\u00f1", "\u00e0"]
            for idx, title in enumerate(titles):
                album = library / "Artist" / f"Album{idx}"
                _write_mp3(
                    album / "01.mp3",
                    [
                        TIT2(encoding=3, text=[title]),
                        TENC(
                            encoding=3,
                            text=[f"VeryLongEncoderValue-{idx}-" + "x" * 80],
                        ),
                    ],
                )
            link_album = library / "Artist" / "LinkedAlbum"
            try:
                os.symlink(outside, link_album, target_is_directory=True)
            except OSError:  # pragma: no cover - symlink privilege absent on Windows
                self.skipTest("symlinks not supported in this environment")

            rules = ts_rules.default_rules()
            notices: list[str] = []
            report = ts_sweep_scan.scan_library(library, rules, notice=notices.append)
            self.assertEqual(report.albums_scanned, 5)
            self.assertEqual(report.albums_skipped, 1)
            self.assertTrue(any("LinkedAlbum" in line for line in notices))
            tenc = next(item for item in report.fields if item.key == "TENC")
            self.assertEqual(len(tenc.samples), ts_sweep_scan.MAX_SAMPLES)
            self.assertTrue(
                all(len(s) <= ts_sweep_scan.MAX_SAMPLE_LEN + 3 for s in tenc.samples)
            )
            accents = next(item for item in report.characters if item.kind == "accents")
            self.assertEqual(len(accents.examples), ts_sweep_scan.MAX_SAMPLES)

            # Also verify notice=None skips symlinked albums silently without error.
            report_quiet = ts_sweep_scan.scan_library(library, rules, notice=None)
            self.assertEqual(report_quiet.albums_skipped, 1)

    def test_scan_empty_library_and_error_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            clean_album = library / "ArtistA" / "CleanAlbum"
            bad_album = library / "ArtistB" / "BadAlbum"
            err_track_album = library / "ArtistC" / "ErrTrack"
            _write_mp3(clean_album / "01.mp3", [TIT2(encoding=3, text=["Plain"])])
            _write_mp3(bad_album / "01.mp3", [TIT2(encoding=3, text=["Bad"])])
            _write_mp3(err_track_album / "01.mp3", [TIT2(encoding=3, text=["Err"])])

            rules = ts_rules.default_rules()
            clean_only_lib = Path(tmp) / "empty_lib"
            clean_only_lib.mkdir()
            empty_report = ts_sweep_scan.scan_library(clean_only_lib, rules)
            empty_text = ts_sweep_scan.format_library_scan_text(
                empty_report, prog="sweep.py"
            )
            self.assertEqual(empty_text.count("(none)"), 3)

            def _fake_album_dirs(root: Path, on_skip: object = None) -> list[Path]:
                if callable(on_skip):
                    on_skip("UnreadableArtist")
                return [clean_album, bad_album, err_track_album]

            real_discover = ts_sweep_scan.ak_album.discover_tracks
            real_inspect = ts_sweep_scan.ts_inspect.inspect_track

            def _fake_discover(album: Path, layout: object) -> object:
                if album == bad_album:
                    raise OSError("album unreadable")
                return real_discover(album, layout)  # type: ignore[arg-type]

            def _fake_inspect(track: Path, active_rules: ts_rules.Rules) -> object:
                if track.parent == err_track_album:
                    raise OSError("track unreadable")
                return real_inspect(track, active_rules)

            notices: list[str] = []
            with (
                mock.patch.object(
                    ts_sweep_scan.library_walk,
                    "album_dirs",
                    side_effect=_fake_album_dirs,
                ),
                mock.patch.object(
                    ts_sweep_scan.ak_album,
                    "discover_tracks",
                    side_effect=_fake_discover,
                ),
                mock.patch.object(
                    ts_sweep_scan.ts_inspect, "inspect_track", side_effect=_fake_inspect
                ),
            ):
                err_report = ts_sweep_scan.scan_library(
                    library, rules, notice=notices.append
                )
                # Also exercise on_skip when notice=None.
                err_report_quiet = ts_sweep_scan.scan_library(
                    library, rules, notice=None
                )

            self.assertEqual(len(err_report.errors), 3)
            self.assertEqual(len(err_report_quiet.errors), 3)
            self.assertTrue(any("UnreadableArtist" in line for line in notices))
            err_text = ts_sweep_scan.format_library_scan_text(
                err_report, prog="sweep.py"
            )
            self.assertIn("Errors:", err_text)
            self.assertIn("album unreadable", err_text)
            self.assertIn("track unreadable", err_text)

    def test_scan_separates_distinct_actions_for_same_field_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album = library / "Artist" / "MixedComm"
            _write_mp3(
                album / "01.mp3",
                [COMM(encoding=3, lang="eng", desc="", text=["ripped by bot"])],
            )
            _write_mp3(
                album / "02.mp3",
                [COMM(encoding=3, lang="eng", desc="", text=["personal note"])],
            )
            rules = ts_rules.parse_rules(
                'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = "^ripped "\n'
            )
            report = ts_sweep_scan.scan_library(library, rules)
            by_key_action = {(item.key, item.action): item for item in report.fields}
            self.assertIn(("COMM:eng:", "remove_if"), by_key_action)
            self.assertIn(("COMM:eng:", "unruled"), by_key_action)
            self.assertEqual(by_key_action[("COMM:eng:", "remove_if")].track_count, 1)
            self.assertEqual(by_key_action[("COMM:eng:", "unruled")].track_count, 1)
            self.assertEqual(
                by_key_action[("COMM:eng:", "remove_if")].samples, ("ripped by bot",)
            )
            self.assertEqual(
                by_key_action[("COMM:eng:", "unruled")].samples, ("personal note",)
            )

    def test_album_needs_change_distinguishes_clean_and_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clean_album = Path(tmp) / "Clean"
            dirty_album = Path(tmp) / "Dirty"
            _write_mp3(clean_album / "01.mp3", [TIT2(encoding=3, text=["Clean"])])
            _write_mp3(
                dirty_album / "01.mp3",
                [
                    TIT2(encoding=3, text=["Dirty"]),
                    TXXX(encoding=3, desc="Junk", text=["val"]),
                ],
            )
            rules = ts_rules.parse_rules(
                'schema = 1\n[fields]\nremove = ["TXXX:Junk"]\n'
            )
            self.assertFalse(ts_sweep_scan.album_needs_change(clean_album, rules))
            self.assertTrue(ts_sweep_scan.album_needs_change(dirty_album, rules))
            # Missing directory returns True so child reports the error rather than skipping.
            self.assertTrue(
                ts_sweep_scan.album_needs_change(Path(tmp) / "DoesNotExist", rules)
            )

    def test_malformed_id3_recorded_as_scan_error_and_marks_album_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album = library / "Artist" / "CorruptAlbum"
            album.mkdir(parents=True)
            (album / "01.mp3").write_bytes(
                b"ID3\x03\x00\x00\xff\xff\xff\xff" + _MINIMAL_MP3_AUDIO
            )
            rules = ts_rules.default_rules()
            report = ts_sweep_scan.scan_library(library, rules)
            self.assertEqual(report.albums_scanned, 1)
            self.assertEqual(report.tracks_scanned, 0)
            self.assertEqual(len(report.errors), 1)
            self.assertIn("unreadable ID3 tag", report.errors[0])
            self.assertTrue(ts_sweep_scan.album_needs_change(album, rules))

    def test_scan_excludes_protected_core_frames_but_keeps_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album = library / "Artist" / "CoreAndDup"
            _write_mp3(
                album / "01.mp3",
                [
                    TIT2(encoding=3, text=["Title"]),
                    TPE1(encoding=3, text=["Artist"]),
                    TALB(encoding=3, text=["Album"]),
                    TDRC(encoding=3, text=["2024"]),
                    TCON(encoding=3, text=["Rock", "Alternative"]),
                    TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000,210"]),
                    TENC(encoding=3, text=["LAME"]),
                    TXXX(encoding=3, desc="Custom", text=["val"]),
                ],
            )
            report = ts_sweep_scan.scan_library(library, ts_rules.default_rules())
            fields_by_key = {item.key: item for item in report.fields}
            for protected_key in (
                "TIT2",
                "TPE1",
                "TALB",
                "TDRC",
                "TCON",
                "TXXX:MP3GAIN_MINMAX",
            ):
                self.assertNotIn(protected_key, fields_by_key)
            self.assertIn("DUPLICATE:TCON", fields_by_key)
            self.assertTrue(fields_by_key["DUPLICATE:TCON"].duplicate)
            self.assertIn("TENC", fields_by_key)
            self.assertIn("TXXX:Custom", fields_by_key)


#: Rules fixing every deterministic consistency check, renames off.
_CONSISTENCY_RULES = 'schema = 1\n[consistency]\nfilenames = "report"\n'


def _spaced_album(album: Path) -> None:
    """Write a one-track album whose artist carries a double space."""
    _write_mp3(
        album / "01 - Some Artist - Song.mp3",
        [
            TIT2(encoding=3, text=["Song"]),
            TPE1(encoding=3, text=["Some  Artist"]),
            TALB(encoding=3, text=[album.name]),
            TRCK(encoding=3, text=["01/01"]),
        ],
    )


class SweepConsistencyTest(unittest.TestCase):
    """Entry 1B consistency findings in the library scan and the apply pre-scan."""

    def test_scan_aggregates_consistency_checks_across_albums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            _spaced_album(library / "ArtistA" / "AlbumOne")
            _spaced_album(library / "ArtistB" / "AlbumTwo")
            rules = ts_rules.parse_rules(_CONSISTENCY_RULES)
            report = ts_sweep_scan.scan_library(library, rules)
            self.assertEqual(report.albums_dirty, 2)
            by_check = {(c.check, c.action): c for c in report.consistency}
            spaces = by_check[("whitespace", "fix")]
            self.assertEqual(spaces.finding_count, 2)
            self.assertEqual(spaces.album_count, 2)
            self.assertTrue(spaces.examples)

            text = ts_sweep_scan.format_library_scan_text(report, prog="sweep.py")
            self.assertIn("Consistency checks:", text)
            self.assertIn("whitespace", text)
            payload = json.loads(ts_sweep_scan.format_library_scan_json(report))
            checks = {item["check"] for item in payload["consistency"]}
            self.assertIn("whitespace", checks)

            nothing = Path(tmp) / "nothing"
            nothing.mkdir()
            empty = ts_sweep_scan.scan_library(nothing, ts_rules.default_rules())
            self.assertEqual(empty.consistency, ())

    def test_entry_1a_rules_report_consistency_but_stay_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album = library / "ArtistA" / "AlbumOne"
            _spaced_album(album)
            rules = ts_rules.default_rules()
            report = ts_sweep_scan.scan_library(library, rules)
            self.assertEqual(report.albums_dirty, 0)
            self.assertEqual(
                {(c.check, c.action) for c in report.consistency},
                {("whitespace", "report")},
            )
            self.assertFalse(ts_sweep_scan.album_needs_change(album, rules))
            fixing = ts_rules.parse_rules(_CONSISTENCY_RULES)
            self.assertTrue(ts_sweep_scan.album_needs_change(album, fixing))

    def test_scan_counts_tag_versions_and_truncates_long_examples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            album = library / "ArtistA" / "AlbumOne"
            album.mkdir(parents=True)
            track = album / "1.mp3"
            track.write_bytes(_MINIMAL_MP3_AUDIO)
            id3 = ID3()
            id3.add(TIT2(encoding=3, text=["A Rather Long Placeholder Title " * 2]))
            id3.add(TPE1(encoding=3, text=["Some Artist"]))
            id3.add(TALB(encoding=3, text=["AlbumOne"]))
            id3.add(TRCK(encoding=3, text=["01/01"]))
            id3.save(track, v2_version=3)
            rules = ts_rules.parse_rules(_CONSISTENCY_RULES)
            report = ts_sweep_scan.scan_library(library, rules)
            by_check = {(c.check, c.action): c for c in report.consistency}
            self.assertIn(("tag_versions", "fix"), by_check)
            names = by_check[("filenames", "report")]
            self.assertTrue(names.examples[0].endswith("..."))
            self.assertLessEqual(
                len(names.examples[0]), ts_sweep_consistency.MAX_EXAMPLE_LEN + 3
            )

    def test_consistency_planning_error_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            _spaced_album(library / "ArtistA" / "AlbumOne")
            rules = ts_rules.parse_rules(_CONSISTENCY_RULES)
            with mock.patch.object(
                ts_sweep_scan.ts_inspect,
                "plan_album_consistency",
                side_effect=OSError("tail unreadable"),
            ):
                report = ts_sweep_scan.scan_library(library, rules)
            self.assertEqual(report.tracks_scanned, 1)
            self.assertEqual(len(report.errors), 1)
            self.assertIn("consistency checks: tail unreadable", report.errors[0])
            self.assertEqual(report.consistency, ())


if __name__ == "__main__":
    unittest.main()
