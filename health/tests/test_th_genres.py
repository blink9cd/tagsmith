"""Unit tests for `th_genres` (genre tally, near-duplicates, apply, lossless undo)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mutagen.apev2 import APEv2
from mutagen.id3 import ID3, TCON, TIT2

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import th_genres as tge  # noqa: E402 - import follows src bootstrap
from ts_health_rules import GenreRules  # noqa: E402 - import follows src bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _write_mp3_with_genre(
    path: Path,
    genre: str | None,
    *,
    with_ape_tail: bool = False,
    v2_version: int = 4,
    encoding: int = 3,
) -> Path:
    """Write a minimal MP3 at *path* with optional `TCON` and optional APEv2 tail."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_FRAME * 4)
    tags = ID3()
    tags.add(TIT2(encoding=encoding, text=[path.stem]))
    if genre is not None:
        tags.add(TCON(encoding=encoding, text=[genre]))
    tags.save(path, v2_version=v2_version)
    if with_ape_tail:
        ape = APEv2()
        ape["MP3GAIN_UNDO"] = "+001,+001,N"
        ape.save(path)
    return path


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class TestScanGenres(unittest.TestCase):
    """Genre tallying, near-duplicate detection, canonical flagging, and mappable counts."""

    def test_counts_near_duplicates_canonical_and_mappable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            alb_a = root / "Artist A" / "Album 1"
            alb_b = root / "Artist B" / "Album 2"
            t1 = _write_mp3_with_genre(alb_a / "01.mp3", "Punk-Pop")
            t2 = _write_mp3_with_genre(alb_a / "02.mp3", "Pop Punk")
            t3 = _write_mp3_with_genre(alb_b / "01.mp3", "Hip Hop")
            t4 = _write_mp3_with_genre(alb_b / "02.mp3", "Hip-Hop")
            t5 = _write_mp3_with_genre(alb_b / "03.mp3", "Rock")
            t6 = _write_mp3_with_genre(alb_b / "04.mp3", None)
            # Raw MP3 with no ID3 header at all.
            t7 = alb_b / "05.mp3"
            t7.write_bytes(_FRAME * 4)
            # Missing track produces a scan error without aborting.
            missing = alb_b / "missing.mp3"

            rules = GenreRules(
                canonical=("Rock", "Pop Punk", "Hip-Hop"),
                mapping={"Punk-Pop": "Pop Punk", "Hip Hop": "Hip-Hop"},
            )
            report = tge.scan_genres(
                [(alb_a, [t1, t2]), (alb_b, [t3, t4, t5, t6, t7, missing])],
                rules,
            )
            self.assertEqual(len(report.counts), 5)
            self.assertEqual(report.mappable_tracks, 2)
            self.assertEqual(set(report.non_canonical), {"Punk-Pop", "Hip Hop"})
            self.assertEqual(len(report.errors), 1)
            pairs = {(p.genre_a, p.genre_b) for p in report.near_duplicates}
            self.assertIn(("Pop Punk", "Punk-Pop"), pairs)
            self.assertIn(("Hip Hop", "Hip-Hop"), pairs)

    def test_case_spacing_and_levenshtein_near_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            alb = Path(tmp).resolve() / "A" / "B"
            t1 = _write_mp3_with_genre(alb / "01.mp3", "Indie Rock")
            t2 = _write_mp3_with_genre(alb / "02.mp3", "Indy Rock")
            t3 = _write_mp3_with_genre(alb / "03.mp3", "Rock")
            t4 = _write_mp3_with_genre(alb / "04.mp3", "rock")
            t5 = _write_mp3_with_genre(alb / "05.mp3", "Synth Pop")
            t6 = _write_mp3_with_genre(alb / "06.mp3", "Synthpop")
            report = tge.scan_genres([(alb, [t1, t2, t3, t4, t5, t6])], GenreRules())
            reasons = {(p.genre_a, p.genre_b): p.reason for p in report.near_duplicates}
            self.assertEqual(reasons[("Indie Rock", "Indy Rock")], "edit distance")
            self.assertEqual(reasons[("Rock", "rock")], "case")
            self.assertEqual(reasons[("Synth Pop", "Synthpop")], "spacing/punctuation")
            self.assertEqual(report.non_canonical, ())


class TestApplyAndUndoGenres(unittest.TestCase):
    """Explicit mapping apply with lossless raw tag-section backup and exact byte undo."""

    def test_apply_rewrites_mapped_tcon_with_tail_and_undo_restores_exact_bytes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3_with_genre(album / "01.mp3", "Punk-Pop", with_ape_tail=True)
            t2 = _write_mp3_with_genre(album / "02.mp3", "Rock")
            orig_t1 = t1.read_bytes()
            orig_t2 = t2.read_bytes()

            rules = GenreRules(
                canonical=("Pop Punk", "Rock"),
                mapping={"Punk-Pop": "Pop Punk"},
            )

            # Dry run leaves disk untouched.
            dry = tge.apply_album_genres(album, [t1, t2], rules, dry_run=True)
            self.assertEqual(dry.status, "would_change")
            self.assertEqual(dry.changed_tracks, (t1,))
            self.assertEqual(t1.read_bytes(), orig_t1)

            # Real apply rewrites t1 only and leaves t2 untouched.
            applied = tge.apply_album_genres(album, [t1, t2], rules)
            self.assertEqual(applied.status, "changed")
            self.assertEqual(applied.changed_tracks, (t1,))
            self.assertEqual(applied.unchanged_count, 1)
            self.assertEqual(ID3(t1)["TCON"].text, ["Pop Punk"])
            self.assertEqual(t2.read_bytes(), orig_t2)
            # Manifest records file_sha256_after.
            genres_root = album / ".tagsmith-health" / "genres"
            run_dir = next(genres_root.iterdir())
            manifest = json.loads(
                (run_dir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertIn("file_sha256_after", manifest["tracks"][0])

            # Lossless undo restores exact original bytes on t1 (including APEv2 tail).
            undone = tge.undo_album_genres(album)
            self.assertEqual(undone.status, "undone")
            self.assertEqual(undone.changed_tracks, (t1,))
            self.assertEqual(t1.read_bytes(), orig_t1)
            self.assertEqual(t2.read_bytes(), orig_t2)

            # Second undo is an unchanged no-op.
            again = tge.undo_album_genres(album)
            self.assertEqual(again.status, "unchanged")

    def test_empty_mapping_no_dirty_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3_with_genre(album / "01.mp3", "Rock")
            self.assertEqual(
                tge.apply_album_genres(album, [t1], GenreRules()).status, "unchanged"
            )
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            # No dirty tracks.
            self.assertEqual(
                tge.apply_album_genres(album, [t1], rules).status, "unchanged"
            )
            # Only unreadable track -> error.
            res_err = tge.apply_album_genres(album, [album / "missing.mp3"], rules)
            self.assertEqual(res_err.status, "error")
            self.assertEqual(len(res_err.errors), 1)
            # Undo with no .tagsmith-health/genres dir -> unchanged.
            self.assertEqual(tge.undo_album_genres(album).status, "unchanged")

            # _rewrite_tcon on a track without TCON is a safe no-op.
            t_no_tcon = _write_mp3_with_genre(album / "02.mp3", None)
            tge._rewrite_tcon(t_no_tcon, {"Punk-Pop": "Pop Punk"})

    def test_symlink_refusal_stem_collision_and_apply_write_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "album"
            t1 = _write_mp3_with_genre(album / "01.mp3", "Punk-Pop")
            other = root / "other"
            other.mkdir()
            _symlink_or_skip(self, album / ".tagsmith-health", other)
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            with self.assertRaises(tge.ak_run_folders.RunFolderLinkError):
                tge.apply_album_genres(album, [t1], rules)
            (album / ".tagsmith-health").unlink()

            # Stem collision in _backup_track_tags raises FileExistsError.
            run_dir = root / "run"
            run_dir.mkdir()
            taken = {"01"}
            with self.assertRaises(FileExistsError):
                tge._backup_track_tags(run_dir, album, t1, taken)

            # Backup/write failure on a track records an error cleanly.
            with mock.patch.object(
                tge, "_rewrite_tcon", side_effect=OSError("disk full")
            ):
                res = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(res.status, "error")
            self.assertEqual(len(res.errors), 1)

    def test_undo_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3_with_genre(album / "01.mp3", "Punk-Pop")
            orig = t1.read_bytes()
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            tge.apply_album_genres(album, [t1], rules)

            genres_root = album / ".tagsmith-health" / "genres"
            # Add an empty run dir (no manifest), a non-run subdir, and a regular file
            # so newest_pending_run skips those three cleanly; a corrupt newer manifest
            # must surface an error rather than silently falling through to an older run.
            (genres_root / "99991231T235959Z-2").mkdir()
            bad_dir = genres_root / "99991231T235958Z-2"
            bad_dir.mkdir()
            (bad_dir / "manifest.json").write_bytes(b"{corrupt")
            (genres_root / "notes").mkdir()
            (genres_root / "stray.txt").write_bytes(b"ignore")

            res_corrupt = tge.undo_album_genres(album)
            self.assertEqual(res_corrupt.status, "error")
            self.assertIn("corrupt", res_corrupt.errors[0][1])

            # Non-object JSON manifest also surfaces an error.
            (bad_dir / "manifest.json").write_bytes(b"[]")
            res_non_obj = tge.undo_album_genres(album)
            self.assertEqual(res_non_obj.status, "error")
            self.assertIn("corrupt", res_non_obj.errors[0][1])

            # Remove the corrupt newer run so undo reaches the valid run.
            (bad_dir / "manifest.json").unlink()
            bad_dir.rmdir()

            # Already-restored file (manual restore before undo) -> unchanged.
            t1.write_bytes(orig)
            res_same = tge.undo_album_genres(album)
            self.assertEqual(res_same.status, "unchanged")
            self.assertEqual(res_same.unchanged_count, 1)

            # Apply again, then mutate audio payload -> undo refuses with error.
            tge.apply_album_genres(album, [t1], rules)
            run_dir = sorted(
                d
                for d in genres_root.iterdir()
                if d.is_dir() and d.name != "notes" and not d.name.startswith("9999")
            )[-1]
            # Inject a non-dict entry into manifest to exercise type guard.
            m_path = run_dir / "manifest.json"
            doc = json.loads(m_path.read_text(encoding="utf-8"))
            doc["tracks"].append("not-a-dict")
            m_path.write_bytes(json.dumps(doc).encode("utf-8"))

            t1.write_bytes(t1.read_bytes() + b"\x00\x00\x00\x00")
            res_audio = tge.undo_album_genres(album)
            self.assertEqual(res_audio.status, "error")
            self.assertIn("audio payload changed", res_audio.errors[0][1])

            # Tamper with head backup length -> rejected by exact length check.
            t1.write_bytes(orig)
            tge.apply_album_genres(album, [t1], rules)
            run_dir2 = sorted(
                d
                for d in genres_root.iterdir()
                if d.is_dir() and d.name != "notes" and not d.name.startswith("9999")
            )[-1]
            m2 = json.loads((run_dir2 / "manifest.json").read_text(encoding="utf-8"))
            head_rel = m2["tracks"][0]["head_backup"]
            orig_head_bytes = (run_dir2 / head_rel).read_bytes()
            (run_dir2 / head_rel).write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00")
            res_len = tge.undo_album_genres(album)
            self.assertEqual(res_len.status, "error")
            self.assertIn("backup length", res_len.errors[0][1])

            # Same-length tampered head backup -> rejected by restored SHA-256 check.
            (run_dir2 / head_rel).write_bytes(b"\x00" * len(orig_head_bytes))
            res_sha = tge.undo_album_genres(album)
            self.assertEqual(res_sha.status, "error")
            self.assertIn("SHA-256", res_sha.errors[0][1])

            # Cover no-head backup branch cleanly in _backup_track_tags + _restore_one_track.
            raw_mp3 = album / "raw.mp3"
            raw_mp3.write_bytes(_FRAME * 4)
            r_dir = album / ".tagsmith-health" / "genres" / "raw-test"
            r_dir.mkdir(parents=True)
            rec = tge._backup_track_tags(r_dir, album, raw_mp3, set())
            self.assertIsNone(rec["head_backup"])
            # Prepend an ID3 tag so file_sha differs while audio_sha matches.
            tags = ID3()
            tags.add(TIT2(encoding=3, text=["x"]))
            tags.save(raw_mp3, v2_version=4)
            path_out, changed = tge._restore_one_track(album, r_dir, rec)
            self.assertEqual(path_out, raw_mp3)
            self.assertTrue(changed)

    def test_v23_preserved_latin1_promoted_and_undo_after_edit_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            # ID3v2.3 track with LATIN1 encoding mapped to non-Latin-1 Unicode genre.
            t1 = _write_mp3_with_genre(
                album / "01.mp3", "J-Pop", v2_version=3, encoding=0
            )
            rules = GenreRules(mapping={"J-Pop": "J-Pop \u2605"})
            applied = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(applied.status, "changed")
            reloaded = ID3(t1, translate=False, load_v1=False)
            self.assertEqual(reloaded.version[:2], (2, 3))
            self.assertEqual(reloaded["TCON"].text, ["J-Pop \u2605"])
            # v2.3 encodes promoted Unicode as UTF-16 (1); v2.4 uses UTF-8 (3).
            self.assertEqual(reloaded["TCON"].encoding, 1)

            t2 = _write_mp3_with_genre(
                album / "02.mp3", "J-Pop", v2_version=4, encoding=0
            )
            self.assertEqual(
                tge.apply_album_genres(album, [t2], rules).status, "changed"
            )
            reloaded2 = ID3(t2, translate=False, load_v1=False)
            self.assertEqual(reloaded2.version[:2], (2, 4))
            self.assertEqual(reloaded2["TCON"].encoding, 3)

            # Post-run tag edit changes file_sha256 without changing audio_sha256 ->
            # undo MUST refuse to clobber.
            reloaded["TIT2"] = TIT2(encoding=3, text=["Edited Later"])
            reloaded.save(t1, v2_version=3)
            # Undo t2's run first, then try undoing t1's run.
            self.assertEqual(tge.undo_album_genres(album).status, "undone")
            res = tge.undo_album_genres(album)
            self.assertEqual(res.status, "error")
            self.assertIn("changed since the run", res.errors[0][1])

    def test_undo_uses_numeric_run_order_not_lexicographic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3_with_genre(album / "01.mp3", "Punk-Pop")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            tge.apply_album_genres(album, [t1], rules)
            genres_root = album / ".tagsmith-health" / "genres"
            real_run = next(genres_root.iterdir())
            # Rename the real run to ...-10 and create an older ...-2 run with
            # state=applied and an invalid entry; run_order must pick -10 over -2.
            run_10 = genres_root / "20261224T120000Z-10"
            real_run.rename(run_10)
            run_2 = genres_root / "20261224T120000Z-2"
            run_2.mkdir()
            (run_2 / "manifest.json").write_bytes(
                json.dumps(
                    {
                        "run_id": run_2.name,
                        "state": "applied",
                        "tracks": [{"path": "missing.mp3", "file_sha256_before": "0"}],
                    }
                ).encode("utf-8")
            )
            undone = tge.undo_album_genres(album)
            self.assertEqual(undone.status, "undone")
            self.assertEqual(undone.changed_tracks, (t1,))

    def test_genres_io_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t_clean = _write_mp3_with_genre(album / "clean.mp3", "Rock")
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            # dry_run with no dirty tracks -> unchanged; with missing track -> error.
            self.assertEqual(
                tge.apply_album_genres(album, [t_clean], rules, dry_run=True).status,
                "unchanged",
            )
            self.assertEqual(
                tge.apply_album_genres(
                    album, [album / "missing.mp3"], rules, dry_run=True
                ).status,
                "error",
            )

            # LATIN1 track mapped to Latin-1-encodable genre keeps encoding=0.
            t_lat = _write_mp3_with_genre(
                album / "lat.mp3", "Punk-Pop", v2_version=4, encoding=0
            )
            self.assertIsNotNone(tge._rewrite_tcon(t_lat, {"Punk-Pop": "Pop Punk"}))
            self.assertEqual(
                ID3(t_lat, translate=False, load_v1=False)["TCON"].encoding, 0
            )

            # Raw MP3 with no ID3v2 and no ID3v1 returns None cleanly.
            raw = album / "raw.mp3"
            raw.write_bytes(_FRAME * 4)
            self.assertIsNone(tge._rewrite_tcon(raw, {"Punk-Pop": "Pop Punk"}))

            # ID3v1-only MP3 (genre index 17 = Rock) upgrades cleanly to v2.4.
            v1_only = album / "v1.mp3"
            v1_tag = b"TAG" + b"\x00" * 124 + bytes([17])
            v1_only.write_bytes(_FRAME * 4 + v1_tag)
            self.assertIsNotNone(tge._rewrite_tcon(v1_only, {"17": "Alt Rock"}))
            self.assertEqual(
                ID3(v1_only, translate=False, load_v1=False)["TCON"].text, ["Alt Rock"]
            )

            # Audio SHA mismatch in rewrite_tcon_atomic raises ValueError and cleans temp.
            with self.assertRaises(ValueError):
                tge._rewrite_tcon(
                    t_lat, {"Pop Punk": "Rock"}, expected_audio_sha="0" * 64
                )

            # _rewrite_tcon returning None during apply does not count as changed.
            t_dirty = _write_mp3_with_genre(album / "dirty.mp3", "Punk-Pop")
            with mock.patch.object(tge, "_rewrite_tcon", return_value=None):
                res_none = tge.apply_album_genres(album, [t_dirty], rules)
            self.assertEqual(res_none.changed_tracks, ())

            # Invalid head_len in manifest raises ValueError.
            with self.assertRaises(ValueError):
                tge.th_genres_io._expect_length(True, "head_len", "01.mp3")

    def test_apply_manifest_write_failure_cleans_up_backups_and_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve()
            t1 = _write_mp3_with_genre(album / "01.mp3", "Punk-Pop")
            before = t1.read_bytes()
            rules = GenreRules(mapping={"Punk-Pop": "Pop Punk"})
            with mock.patch.object(
                tge.th_genres_io, "write_manifest", side_effect=OSError("disk full")
            ):
                res = tge.apply_album_genres(album, [t1], rules)
            self.assertEqual(res.status, "error")
            self.assertEqual(res.changed_tracks, ())
            self.assertEqual(t1.read_bytes(), before)
            genres_root = album / ".tagsmith-health" / "genres"
            self.assertEqual(list(genres_root.iterdir()), [])


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
