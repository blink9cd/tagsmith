"""Unit tests for `ts_records`, `ts_manifest`, and `ts_backup`."""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from mutagen.id3 import COMM, ID3, TENC, TIT2

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
from ak_prune import RunState  # noqa: E402 - follows sys.path bootstrap
from ak_run_folders import MANIFEST_NAME, RunFolderLinkError  # noqa: E402
import ts_backup as tb  # noqa: E402
import ts_errors as te  # noqa: E402
import ts_inspect as ti  # noqa: E402
import ts_manifest as tm  # noqa: E402
import ts_records as tr  # noqa: E402
import ts_rules as tru  # noqa: E402
import ts_tag_slice as tts  # noqa: E402

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: Valid 64-character lowercase SHA-256 hex digest for fixtures.
_DIGEST_A = "a" * 64
_DIGEST_B = "b" * 64
_DIGEST_C = "c" * 64
#: Deterministic timestamp for backup run IDs.
_NOW = datetime(2026, 5, 1, 12, 30, 45, tzinfo=UTC)


def _write_mp3(
    path: Path,
    *,
    frames: list[object] | None = None,
    tail: bytes = b"",
    v2_version: int = 3,
) -> bytes:
    """Create a synthetic MP3 at *path* with optional ID3v2 *frames* and *tail* bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_AUDIO_FRAME)
    if frames:
        id3 = ID3()
        for frame in frames:
            id3.add(frame)
        id3.save(path, v2_version=v2_version)
    if tail:
        with path.open("ab") as handle:
            handle.write(tail)
    return path.read_bytes()


def _id3v1_tail(title: bytes = b"Sample") -> bytes:
    """Build a 128-byte ID3v1 tag starting with ``TAG``."""
    return (b"TAG" + title).ljust(128, b"\x00")[:128]


def _ape_tail() -> bytes:
    """Build a minimal 32-byte APEv2 footer tag."""
    return struct.pack("<8sIIII8s", b"APETAGEX", 2000, 32, 0, 0, bytes(8))


def _sample_rules() -> tru.Rules:
    """Build a ruleset removing `TENC` and fixing untypable characters."""
    return tru.parse_rules(
        'schema = 1\n[fields]\nremove = ["TENC"]\n[characters]\npreset = "keys_only"\n'
    )


def _sample_manifest() -> tr.Manifest:
    """Build a complete Manifest exercising clean, dirty, and error track shapes."""
    return tr.Manifest(
        run_id="20260501T123045Z",
        state=RunState.COMPLETE,
        rules_digest=_DIGEST_C,
        tracks=(
            tr.ManifestTrack(
                path="01 Clean.mp3",
                before=None,
                after=tr.TrackOutcome(status=tr.OutcomeStatus.UNCHANGED),
                undone=False,
            ),
            tr.ManifestTrack(
                path="CD1/02 Dirty.mp3",
                before=tr.TrackBefore(
                    file_sha256_before=_DIGEST_A,
                    audio_sha256=_DIGEST_B,
                    head_len=128,
                    tail_len=128,
                    head_backup="tags/CD1/02 Dirty.id3v2",
                    tail_backup="tags/CD1/02 Dirty.tail",
                ),
                after=tr.TrackOutcome(
                    status=tr.OutcomeStatus.CHANGED,
                    removed_frames=("TENC",),
                    char_changes=(
                        tr.CharChange(
                            frame_key="TIT2",
                            before="Cafe\u0301",
                            after="Cafe",
                        ),
                    ),
                ),
                undone=True,
            ),
            tr.ManifestTrack(
                path="03 Failed.mp3",
                before=None,
                after=tr.TrackOutcome(
                    status=tr.OutcomeStatus.ERROR,
                    error="backup: TagSliceError: bad header",
                ),
                undone=False,
            ),
        ),
    )


def _symlink_or_skip(case: unittest.TestCase, link: Path, target: Path | str) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class RecordsTests(unittest.TestCase):
    """Tests for `ts_records` dataclasses and invariants."""

    def test_manifest_rejects_unknown_schema(self) -> None:
        """Constructing a Manifest with an unknown schema raises ManifestSchemaError."""
        with self.assertRaises(te.ManifestSchemaError):
            tr.Manifest(
                run_id="20260501T123045Z",
                state=RunState.BACKED_UP,
                rules_digest=_DIGEST_A,
                tracks=(),
                schema=99,
            )

    def test_manifest_selected_returns_all_or_single_track(self) -> None:
        """Manifest.selected selects all tracks, one track, or raises TrackNotInRunError."""
        manifest = _sample_manifest()
        self.assertEqual(len(manifest.selected(None)), 3)
        only = manifest.selected("CD1/02 Dirty.mp3")
        self.assertEqual([t.path for t in only], ["CD1/02 Dirty.mp3"])
        with self.assertRaises(te.TrackNotInRunError):
            manifest.selected("99 Missing.mp3")


class ManifestCodecTests(unittest.TestCase):
    """Tests for `ts_manifest` round-trip and strict validation."""

    def test_write_and_read_manifest_round_trip(self) -> None:
        """Manifest round-trips identically through write_manifest and read_manifest."""
        manifest = _sample_manifest()
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            tm.write_manifest(run_dir, manifest)
            loaded = tm.read_manifest(run_dir)
        self.assertEqual(loaded, manifest)

    def test_parse_manifest_rejects_non_utf8_and_bad_json(self) -> None:
        """Invalid UTF-8, invalid JSON, and non-object JSON raise ManifestSchemaError."""
        for bad in (b"\xff\xfe", b"{bad", b"[]"):
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(bad)

    def test_parse_manifest_rejects_bad_top_level_fields(self) -> None:
        """Bad schema, album, run_id, state, or rules_digest raises ManifestSchemaError."""
        base = json.loads(tm.manifest_bytes(_sample_manifest()))
        mutations: list[dict[str, object]] = [
            {**base, "schema": 2},
            {**base, "schema": True},
            {**base, "album": "/other"},
            {**base, "run_id": ""},
            {**base, "state": "bogus"},
            {**base, "rules_digest": "not-a-sha256"},
        ]
        for doc in mutations:
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(json.dumps(doc).encode("utf-8"))

    def test_parse_manifest_rejects_duplicate_and_invalid_track_paths(self) -> None:
        """Duplicate paths, non-MP3 paths, and escaping paths raise ManifestSchemaError."""
        base = json.loads(tm.manifest_bytes(_sample_manifest()))
        track0 = base["tracks"][0]
        bad_track_lists = [
            [track0, track0],
            [{**track0, "path": "01 Clean.txt"}],
            [{**track0, "path": "../escape.mp3"}],
            [{**track0, "path": "/abs.mp3"}],
        ]
        for tracks in bad_track_lists:
            doc = {**base, "tracks": tracks}
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(json.dumps(doc).encode("utf-8"))

    def test_parse_manifest_rejects_inconsistent_before_block(self) -> None:
        """Mismatched head/tail lengths and backups or bad hashes raise ManifestSchemaError."""
        base = json.loads(tm.manifest_bytes(_sample_manifest()))
        dirty_before = base["tracks"][1]["before"]
        bad_befores = [
            {**dirty_before, "file_sha256_before": "short"},
            {**dirty_before, "audio_sha256": "G" * 64},
            {**dirty_before, "head_len": -1},
            {**dirty_before, "tail_len": -5},
            {**dirty_before, "head_len": 10, "head_backup": None},
            {**dirty_before, "head_len": 0, "head_backup": "tags/x.id3v2"},
            {**dirty_before, "tail_len": 10, "tail_backup": None},
            {**dirty_before, "tail_len": 0, "tail_backup": "tags/x.tail"},
            {**dirty_before, "head_backup": "../escape.id3v2"},
        ]
        for before in bad_befores:
            track = {**base["tracks"][1], "before": before}
            doc = {**base, "tracks": [track]}
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(json.dumps(doc).encode("utf-8"))

    def test_parse_manifest_rejects_malformed_after_block(self) -> None:
        """Invalid status, char_changes, or error type raises ManifestSchemaError."""
        base = json.loads(tm.manifest_bytes(_sample_manifest()))
        dirty_after = base["tracks"][1]["after"]
        bad_afters = [
            {**dirty_after, "status": "unknown"},
            {**dirty_after, "removed_frames": "TENC"},
            {**dirty_after, "char_changes": [{"frame_key": "TIT2"}]},
            {**dirty_after, "error": 123},
        ]
        for after in bad_afters:
            track = {**base["tracks"][1], "after": after}
            doc = {**base, "tracks": [track]}
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(json.dumps(doc).encode("utf-8"))

    def test_entry_1b_fields_round_trip_and_entry_1a_manifests_load(self) -> None:
        """renamed_to and consistency_changes round-trip; 1A files lack both."""
        base = json.loads(tm.manifest_bytes(_sample_manifest()))
        legacy = json.loads(json.dumps(base))
        for track in legacy["tracks"]:
            del track["renamed_to"], track["after"]["consistency_changes"]
        loaded = tm.parse_manifest(json.dumps(legacy).encode("utf-8"))
        self.assertEqual(loaded, _sample_manifest())
        track = {**base["tracks"][1], "renamed_to": "CD1/02 - A - B.mp3"}
        track["after"] = {**track["after"], "consistency_changes": ["TIT2: x"]}
        parsed = tm.parse_manifest(json.dumps({**base, "tracks": [track]}).encode())
        self.assertEqual(parsed.tracks[0].renamed_to, "CD1/02 - A - B.mp3")
        assert parsed.tracks[0].after is not None
        self.assertEqual(parsed.tracks[0].after.consistency_changes, ("TIT2: x",))
        for bad in ("02 - A - B.mp3", "CD1/notes.txt", 5):
            doc = {**base, "tracks": [{**track, "renamed_to": bad}]}
            with self.assertRaises(te.ManifestSchemaError):
                tm.parse_manifest(json.dumps(doc).encode("utf-8"))

    def test_read_manifest_refuses_symlink_escape_directory_and_oversized(self) -> None:
        """read_manifest refuses links outside run_dir, non-regular files, and huge files."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside.json"
            outside.write_bytes(tm.manifest_bytes(_sample_manifest()))

            run_link = root / "run_link"
            run_link.mkdir()
            _symlink_or_skip(self, run_link / MANIFEST_NAME, outside)
            with self.assertRaises(te.ManifestSchemaError):
                tm.read_manifest(run_link)

            run_dir = root / "run_dir"
            run_dir.mkdir()
            (run_dir / MANIFEST_NAME).mkdir()
            with self.assertRaises(te.ManifestSchemaError):
                tm.read_manifest(run_dir)

            run_big = root / "run_big"
            run_big.mkdir()
            (run_big / MANIFEST_NAME).write_bytes(b"x" * 64)
            with (
                mock.patch.object(tm, "MAX_MANIFEST_BYTES", 16),
                self.assertRaises(te.ManifestSchemaError),
            ):
                tm.read_manifest(run_big)


class BackupTests(unittest.TestCase):
    """Tests for `ts_backup.back_up_album`."""

    def test_clean_and_dirty_tracks_backup_exact_bytes(self) -> None:
        """Clean tracks get before=None; dirty tracks back up exact .id3v2 and .tail bytes."""
        rules = _sample_rules()
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            clean = album / "01 Clean.mp3"
            dirty_head = album / "02 HeadOnly.mp3"
            dirty_both = album / "CD1" / "03 HeadAndTail.mp3"

            _write_mp3(clean, frames=[TIT2(encoding=3, text=["Clean"])])
            _write_mp3(
                dirty_head,
                frames=[
                    TIT2(encoding=3, text=["Song"]),
                    TENC(encoding=3, text=["LAME"]),
                ],
            )
            tail_bytes = _ape_tail() + _id3v1_tail()
            _write_mp3(
                dirty_both,
                frames=[
                    TIT2(encoding=3, text=["Caf\u00e9"]),
                    COMM(encoding=3, lang="eng", desc="Note", text=["ok"]),
                ],
                tail=tail_bytes,
            )

            tracks = [clean, dirty_head, dirty_both]
            plans = {track: ti.inspect_track(track, rules) for track in tracks}
            run_dir, manifest = tb.back_up_album(album, tracks, plans, rules, _NOW)

            self.assertEqual(manifest.state, RunState.BACKED_UP)
            self.assertEqual(manifest.rules_digest, rules.digest)
            self.assertEqual(tm.read_manifest(run_dir), manifest)

            by_path = {entry.path: entry for entry in manifest.tracks}
            # Clean track has before=None, status unchanged, and no backup files.
            clean_entry = by_path["01 Clean.mp3"]
            self.assertIsNone(clean_entry.before)
            self.assertIsNotNone(clean_entry.after)
            assert clean_entry.after is not None
            self.assertEqual(clean_entry.after.status, tr.OutcomeStatus.UNCHANGED)
            self.assertFalse((run_dir / "tags" / "01 Clean.id3v2").exists())

            # Dirty head-only track backs up exact head bytes and no tail.
            head_entry = by_path["02 HeadOnly.mp3"]
            self.assertIsNotNone(head_entry.before)
            assert head_entry.before is not None
            head_slice = tts.slice_mp3(dirty_head)
            self.assertEqual(
                head_entry.before.file_sha256_before, head_slice.file_sha256
            )
            self.assertEqual(head_entry.before.audio_sha256, head_slice.audio_sha256)
            self.assertEqual(head_entry.before.head_len, head_slice.head_end)
            self.assertEqual(head_entry.before.tail_len, 0)
            self.assertIsNotNone(head_entry.before.head_backup)
            self.assertIsNone(head_entry.before.tail_backup)
            assert head_entry.before.head_backup is not None
            self.assertEqual(
                (run_dir / head_entry.before.head_backup).read_bytes(),
                tts.read_head_bytes(dirty_head, head_slice),
            )

            # Dirty head+tail track backs up both .id3v2 and .tail bytes.
            both_entry = by_path["CD1/03 HeadAndTail.mp3"]
            self.assertIsNotNone(both_entry.before)
            assert both_entry.before is not None
            both_slice = tts.slice_mp3(dirty_both)
            self.assertEqual(both_entry.before.head_len, both_slice.head_end)
            self.assertEqual(both_entry.before.tail_len, len(tail_bytes))
            self.assertIsNotNone(both_entry.before.head_backup)
            self.assertIsNotNone(both_entry.before.tail_backup)
            assert both_entry.before.head_backup is not None
            assert both_entry.before.tail_backup is not None
            self.assertEqual(
                (run_dir / both_entry.before.head_backup).read_bytes(),
                tts.read_head_bytes(dirty_both, both_slice),
            )
            self.assertEqual(
                (run_dir / both_entry.before.tail_backup).read_bytes(),
                tail_bytes,
            )
            self.assertEqual(
                both_entry.before.audio_sha256,
                hashlib.sha256(_AUDIO_FRAME).hexdigest(),
            )

    def test_dirty_track_with_tail_only_no_head(self) -> None:
        """A dirty track with head_end=0 and tail>0 writes only .tail backup."""
        rules = _sample_rules()
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            track = album / "01 TailOnly.mp3"
            tail_bytes = _id3v1_tail()
            _write_mp3(track, tail=tail_bytes)
            fake_plan = ti.TrackPlan(
                path=track,
                field_findings=(
                    ti.FieldFinding(
                        key="TENC",
                        action=ti.FieldAction.REMOVE,
                        sample="LAME",
                    ),
                ),
                text_checks=(),
            )
            run_dir, manifest = tb.back_up_album(
                album, [track], {track: fake_plan}, rules, _NOW
            )
            entry = manifest.tracks[0]
            self.assertIsNotNone(entry.before)
            assert entry.before is not None
            self.assertEqual(entry.before.head_len, 0)
            self.assertIsNone(entry.before.head_backup)
            self.assertEqual(entry.before.tail_len, len(tail_bytes))
            assert entry.before.tail_backup is not None
            self.assertEqual(
                (run_dir / entry.before.tail_backup).read_bytes(),
                tail_bytes,
            )

    def test_run_id_collision_and_per_track_errors(self) -> None:
        """Same-second runs get -2 suffix; slice/stem errors record per-track ERROR."""
        rules = _sample_rules()
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            good = album / "01 Good.mp3"
            bad_slice = album / "02 Corrupt.mp3"
            _write_mp3(
                good,
                frames=[
                    TIT2(encoding=3, text=["Song"]),
                    TENC(encoding=3, text=["LAME"]),
                ],
            )
            bad_slice.write_bytes(b"ID3\xff\x00\x00\x00\x00\x00\x00" + _AUDIO_FRAME)
            fake_bad_plan = ti.TrackPlan(
                path=bad_slice,
                field_findings=(
                    ti.FieldFinding(
                        key="TENC",
                        action=ti.FieldAction.REMOVE,
                        sample="LAME",
                    ),
                ),
                text_checks=(),
            )
            plans = {
                good: ti.inspect_track(good, rules),
                bad_slice: fake_bad_plan,
            }
            run1, m1 = tb.back_up_album(album, [good, bad_slice], plans, rules, _NOW)
            run2, m2 = tb.back_up_album(album, [good], plans, rules, _NOW)
            self.assertEqual(run1.name, "20260501T123045Z")
            self.assertEqual(run2.name, "20260501T123045Z-2")
            self.assertEqual(m2.run_id, "20260501T123045Z-2")
            self.assertIsNotNone(m1.tracks[0].before)
            self.assertIsNone(m1.tracks[1].before)
            assert m1.tracks[1].after is not None
            self.assertEqual(m1.tracks[1].after.status, tr.OutcomeStatus.ERROR)
            self.assertIn("TagSliceError", m1.tracks[1].after.error or "")

    def test_stem_collision_records_backup_error(self) -> None:
        """Two tracks sharing a backup stem fail the second track instead of overwriting."""
        rules = _sample_rules()
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            t1 = album / "01 Same.mp3"
            _write_mp3(
                t1,
                frames=[
                    TIT2(encoding=3, text=["Song"]),
                    TENC(encoding=3, text=["LAME"]),
                ],
            )
            plan = ti.inspect_track(t1, rules)
            # Passing the same track path twice forces a stem collision on the second.
            _run_dir, manifest = tb.back_up_album(
                album, [t1, t1], {t1: plan}, rules, _NOW
            )
            self.assertIsNotNone(manifest.tracks[0].before)
            self.assertIsNone(manifest.tracks[1].before)
            assert manifest.tracks[1].after is not None
            self.assertEqual(manifest.tracks[1].after.status, tr.OutcomeStatus.ERROR)
            self.assertIn("FileExistsError", manifest.tracks[1].after.error or "")

    def test_linked_run_folder_is_refused(self) -> None:
        """back_up_album refuses a symlinked .tagsmith folder before writing."""
        rules = _sample_rules()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "album"
            album.mkdir()
            outside = root / "outside"
            outside.mkdir()
            _symlink_or_skip(self, album / ".tagsmith", outside)
            with self.assertRaises(RunFolderLinkError):
                tb.back_up_album(album, [], {}, rules, _NOW)


if __name__ == "__main__":
    unittest.main()
