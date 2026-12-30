"""Tests for the sidecar backup, atomic write, record, and byte-exact undo."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ta_sidecar as sc  # noqa: E402 - import follows the src sys.path bootstrap
import ts_peer_runs  # noqa: E402 - on sys.path through ta_located
from ta_layout import SIDECAR_RECORD  # noqa: E402
from ta_types import IMAGE_LIMIT_BYTES, ArtError  # noqa: E402


class RecordCapTest(unittest.TestCase):
    def test_the_tag_halfs_record_cap_is_the_art_readers(self) -> None:
        # The tag half judges an art run undone from this record; a different cap
        # would let one half read a record the other cannot.
        self.assertEqual(ts_peer_runs.MAX_SIDECAR_RECORD_BYTES, IMAGE_LIMIT_BYTES)


class SidecarTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name).resolve()
        self.album = root / "album"
        self.run_dir = root / "album" / ".tagsmith-art" / "run"
        self.run_dir.mkdir(parents=True)

    def _names(self) -> list[str]:
        return sorted(p.name for p in self.album.iterdir() if p.is_file())

    def _run(self, write: sc.SidecarWrite, present: tuple[str, ...] = ()) -> None:
        entries = sc.back_up_sidecars(self.album, self.run_dir, write, present=present)
        sc.write_sidecars(self.album, self.run_dir, entries, write)

    def test_write_new_sidecar_then_undo_removes_it(self) -> None:
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        entries = sc.back_up_sidecars(self.album, self.run_dir, write, present=())
        written = sc.write_sidecars(self.album, self.run_dir, entries, write)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"new")
        self.assertFalse(written[0].existed)
        undo = sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(undo.errors, ())
        self.assertFalse((self.album / "folder.jpg").exists())
        self.assertTrue(all(e.undone for e in sc.read_record(self.run_dir)))

    def test_replacing_restores_every_original_byte_for_byte(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old jpg")
        (self.album / "Folder.png").write_bytes(b"old png")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"), ("Folder.png",))
        self.assertFalse((self.album / "Folder.png").exists())
        sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"old jpg")
        self.assertEqual((self.album / "Folder.png").read_bytes(), b"old png")

    def test_an_upper_case_sidecar_is_replaced_by_the_lower_case_name(self) -> None:
        # Passes on case-sensitive and case-insensitive folders alike: on the latter,
        # "folder.jpg" and "Folder.jpg" are one file, and the new file must survive.
        (self.album / "Folder.jpg").write_bytes(b"old")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"), ("Folder.jpg",))
        self.assertEqual(self._names(), ["folder.jpg"])
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"new")

    def test_undo_restores_the_upper_case_original_under_its_name(self) -> None:
        (self.album / "Folder.jpg").write_bytes(b"old upper")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        undo = sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(undo.errors, ())
        self.assertEqual(self._names(), ["Folder.jpg"])
        self.assertEqual((self.album / "Folder.jpg").read_bytes(), b"old upper")

    def test_the_target_name_in_present_is_not_recorded_twice(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old")
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        entries = sc.back_up_sidecars(
            self.album, self.run_dir, write, present=("folder.jpg", "FOLDER.JPG")
        )
        self.assertEqual([e.name for e in entries], ["folder.jpg"])

    def test_a_present_name_that_is_not_on_disk_is_recorded_as_absent(self) -> None:
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        entries = sc.back_up_sidecars(
            self.album, self.run_dir, write, present=("cover.png",)
        )
        self.assertEqual(
            [(e.name, e.existed) for e in entries],
            [("folder.jpg", False), ("cover.png", False)],
        )
        sc.write_sidecars(self.album, self.run_dir, entries, write)
        self.assertEqual(self._names(), ["folder.jpg"])

    def test_a_sidecar_changed_since_the_run_is_left_alone(self) -> None:
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.album / "folder.jpg").write_bytes(b"edited by hand")
        undo = sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(len(undo.errors), 1)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"edited by hand")

    def test_undo_twice_and_a_run_without_a_record(self) -> None:
        self.assertEqual(
            sc.undo_sidecars(self.album, self.run_dir), sc.SidecarUndo((), ())
        )
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(sc.undo_sidecars(self.album, self.run_dir).errors, ())

    def test_a_backup_that_no_longer_matches_is_an_error(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.run_dir / "sidecar" / "folder.jpg").write_bytes(b"tampered")
        self.assertEqual(len(sc.undo_sidecars(self.album, self.run_dir).errors), 1)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"new")

    def test_a_missing_backup_is_an_error(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.run_dir / "sidecar" / "folder.jpg").unlink()
        self.assertEqual(len(sc.undo_sidecars(self.album, self.run_dir).errors), 1)

    def test_an_original_already_back_in_place_is_not_an_error(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.album / "folder.jpg").write_bytes(b"old")
        undo = sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(undo.errors, ())
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"old")

    def test_a_created_sidecar_already_gone_is_not_an_error(self) -> None:
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.album / "folder.jpg").unlink()
        self.assertEqual(sc.undo_sidecars(self.album, self.run_dir).errors, ())

    def test_an_unreadable_record_is_an_art_error(self) -> None:
        (self.run_dir / SIDECAR_RECORD).write_bytes(b"{not json")
        with self.assertRaises(ArtError):
            sc.read_record(self.run_dir)
        (self.run_dir / SIDECAR_RECORD).write_bytes(
            b'{"schema": 1, "entries": [{"bogus": 1}]}'
        )
        with self.assertRaises(ArtError):
            sc.read_record(self.run_dir)

    def test_a_linked_sidecar_is_refused_not_followed(self) -> None:
        target = self.album / "elsewhere.jpg"
        target.write_bytes(b"x")
        os.symlink(target, self.album / "folder.jpg")
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        with self.assertRaises(OSError):
            sc.back_up_sidecars(self.album, self.run_dir, write, present=())

    def test_a_death_after_the_write_still_undoes_to_the_original(self) -> None:
        (self.album / "Folder.jpg").write_bytes(b"old upper")
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        entries = sc.back_up_sidecars(self.album, self.run_dir, write, present=())
        real = sc.write_record
        calls: list[int] = []

        def die_on_record(run_dir: Path, recorded: object) -> None:
            calls.append(1)
            if len(calls) == 1:
                raise OSError("died")
            real(run_dir, recorded)  # type: ignore[arg-type]

        with mock.patch.object(sc, "write_record", side_effect=die_on_record):
            try:
                sc.write_sidecars(self.album, self.run_dir, entries, write)
            except OSError:
                pass
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"new")
        undo = sc.undo_sidecars(self.album, self.run_dir)
        self.assertEqual(undo.errors, ())
        self.assertEqual(self._names(), ["Folder.jpg"])
        self.assertEqual((self.album / "Folder.jpg").read_bytes(), b"old upper")

    def test_an_errored_entry_stays_pending_for_a_retry(self) -> None:
        (self.album / "folder.jpg").write_bytes(b"old")
        self._run(sc.SidecarWrite(name="folder.jpg", data=b"new"))
        (self.album / "folder.jpg").write_bytes(b"edited by hand")
        self.assertEqual(len(sc.undo_sidecars(self.album, self.run_dir).errors), 1)
        self.assertFalse(any(e.undone for e in sc.read_record(self.run_dir)))
        (self.album / "folder.jpg").write_bytes(b"new")
        self.assertEqual(sc.undo_sidecars(self.album, self.run_dir).errors, ())
        self.assertEqual((self.album / "folder.jpg").read_bytes(), b"old")

    def test_present_names_differing_only_in_case_are_one_entry(self) -> None:
        (self.album / "Cover.png").write_bytes(b"png")
        write = sc.SidecarWrite(name="folder.jpg", data=b"new")
        entries = sc.back_up_sidecars(
            self.album, self.run_dir, write, present=("cover.png", "Cover.png")
        )
        self.assertEqual([e.name for e in entries], ["folder.jpg", "Cover.png"])
        sc.write_sidecars(self.album, self.run_dir, entries, write)
        self.assertEqual(self._names(), ["folder.jpg"])

    def test_undo_unlink_syncs_album_folder(self) -> None:
        from unittest import mock

        import ta_sidecar

        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            run_dir = album / ".tagsmith-art" / "20261215T100000Z"
            run_dir.mkdir(parents=True)
            sidecar = album / "cover.jpg"
            data = b"new-cover"
            sidecar.write_bytes(data)
            entry = ta_sidecar.SidecarEntry(
                name="cover.jpg",
                existed=False,
                sha256_before=None,
                sha256_after=ta_sidecar.sha256_hex(data),
                backup=None,
            )
            with mock.patch.object(ta_sidecar.ak_files, "sync_folder") as sync_mock:
                err, changed = ta_sidecar._undo_one(album, run_dir, entry, (entry,))
            self.assertIsNone(err)
            self.assertTrue(changed)
            self.assertFalse(sidecar.exists())
            sync_mock.assert_called_once_with(album)


if __name__ == "__main__":
    unittest.main()
