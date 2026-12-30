"""Tests for what the fix record tells a reader: changes, notes, squareness, pictures.

The first cases run `fix.main` on whole albums. The rest damage a run folder between
its half's apply and the record being written, since the album has changed by then: no
damage may fail the fix or lose its record. No socket opens; every name is invented.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ta_apply  # noqa: E402 - on sys.path through fix_case
import ta_find  # noqa: E402 - on sys.path through fix_case
import ta_read  # noqa: E402 - on sys.path through fix_case
import tf_media  # noqa: E402 - on sys.path through fix_case
import ts_manifest  # noqa: E402 - on sys.path through fix_case
import ts_run  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase  # noqa: E402 - beside this module
from ts_records import Manifest, MediaPair  # noqa: E402 - through fix_case

_OK: Final = 0
_ERRORS: Final = 1
_INTERRUPTED: Final = 130
#: A cover the rules accept as it is.
_FINE: Final = af.jpeg_bytes(1000, 1000)
#: The owner's 7200 by 7278 cover at a sixth of its size, carrying metadata to strip.
_OFF_SQUARE: Final = af.png_bytes(1200, 1213, text="note")
#: What `spoil` does to a run folder once its half has finished.
Spoil = Callable[[Path], None]


class Entry6Case(FixCase):
    """An album fixture that reads the record's pictures and damages its runs."""

    def art_dir(self) -> Path:
        """The one art run's folder."""
        parent = self.album / ".tagsmith-art"
        (run_dir,) = (p for p in parent.iterdir() if not p.name.startswith("."))
        return run_dir

    def pictures(self) -> list[str]:
        """The names beside the record and its lock in the fix's folder."""
        (run_dir,) = self.fix_runs()
        own = ("record.json", "running.lock")
        return sorted(p.name for p in run_dir.iterdir() if p.name not in own)

    def spoil_art(self, spoil: Spoil) -> Any:
        """A patch running the real art apply, then *spoil* on its run folder."""
        real = ta_apply.apply_album_art

        def run(*args: Any, **kwargs: Any) -> Any:
            report = real(*args, **kwargs)
            spoil(self.art_dir())
            return report

        return mock.patch.object(ta_apply, "apply_album_art", run)

    def spoil_tags(self, spoil: Spoil) -> Any:
        """A patch running the real tag apply, then *spoil* on its run folder."""
        real = ts_run.apply_album

        def run(*args: Any, **kwargs: Any) -> Any:
            report = real(*args, **kwargs)
            assert report.run_id is not None
            spoil(self.album / ".tagsmith" / report.run_id)
            return report

        return mock.patch.object(ts_run, "apply_album", run)

    def turn_renames_on(self) -> None:
        """Rewrite the rules file so tracks are renamed from their tags."""
        self.rules.write_text(
            f"{fix_case.RULES_TEXT}\n[consistency]\nrename_tracks = true\n",
            encoding="utf-8",
            newline="\n",
        )

    def dirty_track(self) -> None:
        """A track with a tag to remove and cover metadata to strip, and no sidecar."""
        self.track(cover=_OFF_SQUARE, tenc=True, mime="image/png")


def edit_manifest(**fields: Any) -> Spoil:
    """A `Spoil` rewriting the run's manifest with *fields* replaced."""

    def spoil(run_dir: Path) -> None:
        manifest: Manifest = ts_manifest.read_manifest(run_dir)
        ts_manifest.write_manifest(run_dir, dataclasses.replace(manifest, **fields))

    return spoil


class RecordTest(Entry6Case):
    """What a sound fix records."""

    def test_changes_off_square_text_and_pictures(self) -> None:
        self.turn_renames_on()
        frames = {
            **fix_case.TAGS,
            "TPE1": "Example Band",
            "TIT2": "Song",
            "TRCK": "1/1",
            "TENC": "Example Encoder",
        }
        af.write_mp3_with_pictures(
            self.album / "track one.mp3",
            [(fix_case.FRONT, "image/png", _OFF_SQUARE, "")],
            frames=frames,
        )
        code, _out, err = self.run_fix()
        self.assertEqual((code, err), (_OK, ""))
        record = self.record()
        (track,) = record["tracks"]
        self.assertNotEqual(track["path"], "track one.mp3")
        self.assertTrue((self.album / track["path"]).is_file())
        self.assertEqual(track["changes"][0], "Removed Encoded by")
        self.assertIn(f"Renamed to {track['path']}", track["changes"])
        self.assertEqual(track["changes"][-1], "cover metadata stripped")
        self.assertEqual(record["off_square_text"], "1%")
        self.assertEqual(record["media"], {"before": "after.png", "after": "after.png"})
        self.assertEqual(record["notes"], [])
        (run_dir,) = self.fix_runs()
        self.assertEqual((run_dir / "before.png").read_bytes(), _OFF_SQUARE)
        after = (run_dir / "after.png").read_bytes()
        self.assertEqual(after, (self.album / "folder.png").read_bytes())
        self.assertNotEqual(after, _OFF_SQUARE)

    def test_changes_follow_their_track_past_a_name_another_one_wants(self) -> None:
        # The first track wants the name the second is renamed away from: it is refused,
        # since renames run one at a time, and neither may be told the other's changes.
        self.turn_renames_on()
        first, second, third = (
            f"0{number} - Example Band - {title}.mp3"
            for number, title in enumerate(("One", "Two", "Three"), start=1)
        )
        for number, (name, title, extra) in enumerate(
            (
                ("a.mp3", "One", {"TENC": "Example Encoder"}),
                (first, "Two", {}),
                ("c.mp3", "Three", {"TENC": "Example Encoder"}),
            ),
            start=1,
        ):
            tags = {"TPE1": "Example Band", "TIT2": title, "TRCK": f"{number}/3"}
            af.write_mp3_with_pictures(
                self.album / name, [], frames={**fix_case.TAGS, **tags, **extra}
            )
        self.run_fix()
        changes = {t["path"]: t["changes"] for t in self.record()["tracks"]}
        self.assertEqual(
            changes,
            {
                "a.mp3": ["Removed Encoded by", 'Track: "1/3" → "01/03"'],
                second: ['Track: "2/3" → "02/03"', f"Renamed to {second}"],
                third: [
                    "Removed Encoded by",
                    'Track: "3/3" → "03/03"',
                    f"Renamed to {third}",
                ],
            },
        )
        self.assertFalse((self.album / first).exists())

    def test_a_sidecar_written_alone_is_a_note(self) -> None:
        self.track(cover=_FINE)
        code, _out, err = self.run_fix()
        self.assertEqual((code, err), (_OK, ""))
        record = self.record()
        self.assertEqual(record["notes"], ["Created folder.jpg"])
        self.assertEqual(record["tracks"][0]["changes"], [])
        self.assertIsNone(record["off_square_text"])
        self.assertEqual(record["media"], {"before": "after.jpg", "after": "after.jpg"})

    def test_a_clean_square_album_has_nothing_to_tell(self) -> None:
        self.clean_track(_FINE)
        code, _out, err = self.run_fix()
        self.assertEqual((code, err), (_OK, ""))
        record = self.record()
        self.assertIsNone(record["off_square_text"])
        self.assertIsNone(record["media"])
        self.assertEqual(record["notes"], [])
        self.assertEqual(record["tracks"][0]["changes"], [])
        self.assertEqual(self.pictures(), [])

    def test_an_album_with_no_cover_has_no_squareness(self) -> None:
        self.track(cover=None)
        self.run_fix()
        self.assertIsNone(self.record()["off_square_text"])

    def test_a_backed_up_sidecar_is_the_picture_before(self) -> None:
        (self.album / "folder.png").write_bytes(_OFF_SQUARE)
        self.dirty_track()
        self.run_fix()
        backup = self.art_dir() / "sidecar" / "folder.png"
        (run_dir,) = self.fix_runs()
        self.assertEqual(self.record()["media"]["before"], "after.png")  # one picture
        self.assertTrue(os.path.samefile(backup, run_dir / "before.png"))

    def test_json_carries_the_new_fields(self) -> None:
        self.dirty_track()
        _code, out, _err = self.run_fix("--json")
        self.assertEqual(json.loads(out)["record"], self.record())


class AsItGoesTest(Entry6Case):
    """Each field is empty until its step, then in the record at once."""

    def test_each_step_adds_its_own(self) -> None:
        self.track(
            cover=af.png_bytes(500, 505, text="note"), tenc=True, mime="image/png"
        )
        seen: list[dict[str, Any]] = []

        def look_then(real: Any) -> Any:
            def run(*args: Any, **kwargs: Any) -> Any:
                seen.append(self.record())
                return real(*args, **kwargs)

            return run

        with (
            mock.patch.object(ts_run, "apply_album", look_then(ts_run.apply_album)),
            mock.patch.object(
                ta_apply, "apply_album_art", look_then(ta_apply.apply_album_art)
            ),
            mock.patch.object(ta_find, "find_album", look_then(ta_find.find_album)),
        ):
            self.run_fix()
        first, after_tags, after_scan = seen
        self.assertEqual(first["tracks"][0]["changes"], [])
        self.assertEqual(
            (first["notes"], first["off_square_text"], first["media"]), ([], None, None)
        )
        self.assertEqual(after_tags["tracks"][0]["changes"], ["Removed Encoded by"])
        self.assertIsNone(after_tags["media"])
        self.assertEqual(
            after_scan["tracks"][0]["changes"],
            ["Removed Encoded by", "cover metadata stripped"],
        )
        self.assertEqual(after_scan["off_square_text"], "1%")
        self.assertEqual(after_scan["media"]["after"], "after.png")

    def test_an_interrupted_art_step_still_tells_what_it_did(self) -> None:
        self.dirty_track()

        def stop(_run_dir: Path) -> None:
            raise KeyboardInterrupt

        with self.spoil_art(stop):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _INTERRUPTED)
        record = self.record()
        self.assertEqual(record["tracks"][0]["changes"][-1], "cover metadata stripped")
        self.assertEqual(record["media"]["before"], "after.png")  # one picture
        self.assertIsNone(record["off_square_text"])

    def test_a_tag_step_that_raised_is_keyed_by_the_names_the_record_has(self) -> None:
        self.dirty_track()

        def rename_then_stop(run_dir: Path) -> None:
            manifest = ts_manifest.read_manifest(run_dir)
            (track,) = manifest.tracks
            edit_manifest(tracks=(dataclasses.replace(track, renamed_to="new.mp3"),))(
                run_dir
            )
            raise OSError("late")

        with self.spoil_tags(rename_then_stop):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        (track,) = self.record()["tracks"]
        self.assertEqual(track["path"], "01.mp3")
        self.assertEqual(track["changes"], ["Removed Encoded by"])

    def test_a_tag_step_that_raised_reads_manifest_track_error(self) -> None:
        self.dirty_track()

        def fail_with_error(run_dir: Path) -> None:
            (track,) = ts_manifest.read_manifest(run_dir).tracks
            assert track.after is not None
            bad = dataclasses.replace(track.after, error="manifest write error")
            edit_manifest(tracks=(dataclasses.replace(track, after=bad),))(run_dir)
            raise OSError("late")

        with self.spoil_tags(fail_with_error):
            code, _out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.record()["tracks"][0]["error"], "manifest write error")

    def test_a_scan_that_fails_leaves_no_squareness(self) -> None:
        self.dirty_track()
        real = ta_read.read_album
        calls: list[int] = []

        def second_fails(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:
                raise OSError("unreadable")
            return real(*args, **kwargs)

        with mock.patch.object(ta_read, "read_album", second_fails):
            self.run_fix()
        self.assertIsNone(self.record()["off_square_text"])


class DamagedRunTest(Entry6Case):
    """A run folder that cannot be read costs its details, never the fix or its record."""

    def assert_still_fixed(self, code: int, out: str) -> dict[str, Any]:
        """The fix ended well with both runs and verdicts recorded; its record."""
        self.assertEqual(code, _OK)
        self.assertIn("tags changed 1 · art changed 2 · errors 0", out)
        record = self.record()
        self.assertIsNotNone(record["tags_run"])
        self.assertIsNotNone(record["art_run"])
        self.assertEqual(record["tracks"][0]["outcome"], "changed")
        return record

    def test_a_missing_or_malformed_manifest(self) -> None:
        def missing(run_dir: Path) -> None:
            (run_dir / "manifest.json").unlink()

        def malformed(run_dir: Path) -> None:
            (run_dir / "manifest.json").write_bytes(b"{")

        def unwritable(run_dir: Path) -> None:
            # A lone surrogate reads as JSON, but no record can hold it as UTF-8.
            edit_manifest(notes=("\ud800",))(run_dir)

        for spoil in (missing, malformed, unwritable):
            with self.subTest(spoil=spoil.__name__):
                self.setUp()
                self.dirty_track()
                with self.spoil_art(spoil):
                    code, out, err = self.run_fix()
                record = self.assert_still_fixed(code, out)
                self.assertEqual(record["tracks"][0]["changes"], ["Removed Encoded by"])
                self.assertEqual((record["notes"], record["media"]), ([], None))
                self.assertIn("fix: the record lacks details of ", err)

    def test_a_missing_tag_manifest_keeps_the_art_details(self) -> None:
        self.dirty_track()
        with self.spoil_tags(lambda run_dir: (run_dir / "manifest.json").unlink()):
            _code, _out, err = self.run_fix()
        record = self.record()
        self.assertEqual(record["tracks"][0]["changes"], ["cover metadata stripped"])
        self.assertIsNotNone(record["media"])
        self.assertIn("fix: the record lacks details of ", err)

    def test_an_older_manifest_records_nothing_and_is_no_problem(self) -> None:
        self.dirty_track()

        def older(run_dir: Path) -> None:
            path = run_dir / "manifest.json"
            document = json.loads(path.read_text(encoding="utf-8"))
            del document["media"], document["notes"]
            for track in document["tracks"]:
                del track["after"]["changes"]
            path.write_text(json.dumps(document), encoding="utf-8", newline="\n")

        with self.spoil_art(older):
            code, out, err = self.run_fix()
        record = self.assert_still_fixed(code, out)
        self.assertEqual((record["notes"], record["media"], err), ([], None, ""))

    def test_no_cover_on_a_side_is_not_the_same_as_no_pictures(self) -> None:
        self.dirty_track()
        with self.spoil_art(edit_manifest(media=MediaPair(None, "after.png"))):
            self.run_fix()
        self.assertEqual(self.record()["media"], {"before": None, "after": "after.png"})
        self.assertEqual(self.pictures(), ["after.png"])

    def test_the_tag_notes_come_first(self) -> None:
        self.dirty_track()
        with (
            self.spoil_tags(edit_manifest(notes=("tag note",))),
            self.spoil_art(edit_manifest(notes=("Updated folder.jpg",))),
        ):
            self.run_fix()
        self.assertEqual(self.record()["notes"], ["tag note", "Updated folder.jpg"])

    def test_a_picture_that_cannot_be_taken_leaves_the_pair_out(self) -> None:
        outside = self.home / "outside.png"
        outside.write_bytes(_OFF_SQUARE)

        def gone(run_dir: Path) -> None:
            (run_dir / "before.png").unlink()

        def linked(run_dir: Path) -> None:
            gone(run_dir)
            self.symlink_or_skip(run_dir / "before.png", outside)

        def linked_inside(run_dir: Path) -> None:
            gone(run_dir)
            self.symlink_or_skip(run_dir / "before.png", "after.png")

        def linked_folder(run_dir: Path) -> None:
            self.symlink_or_skip(
                run_dir / "pictures", self.home, target_is_directory=True
            )
            edit_manifest(media=MediaPair("pictures/outside.png", "after.png"))(run_dir)

        def folder(run_dir: Path) -> None:
            gone(run_dir)
            (run_dir / "before.png").mkdir()

        for spoil in (gone, linked, linked_inside, linked_folder, folder):
            with self.subTest(spoil=spoil.__name__):
                self.setUp()
                (self.home / "outside.png").write_bytes(_OFF_SQUARE)
                self.dirty_track()
                with self.spoil_art(spoil):
                    code, out, err = self.run_fix()
                record = self.assert_still_fixed(code, out)
                self.assertIsNone(record["media"])
                # The rest of the art half's details are still told.
                self.assertEqual(
                    record["tracks"][0]["changes"][-1], "cover metadata stripped"
                )
                self.assertIn("fix: the record lacks details of ", err)
                (run_dir,) = self.fix_runs()
                self.assertFalse(os.path.lexists(run_dir / "before.png"))


class TakePictureTest(Entry6Case):
    """`take_picture` links a picture in, or copies it, and never writes through a link."""

    def setUp(self) -> None:
        """An art run folder with one picture, and a fix folder."""
        super().setUp()
        self.art = self.home / "art"
        self.fix_dir = self.home / "fix"
        self.art.mkdir()
        self.fix_dir.mkdir()
        self.source = self.art / "before.png"
        self.source.write_bytes(_OFF_SQUARE)
        self.target = self.fix_dir / "before.png"

    def take(self) -> str:
        """Take the picture into the fix folder; its name there."""
        return tf_media.take_picture(self.art, "before.png", self.fix_dir, "before")

    def test_it_is_a_hard_link(self) -> None:
        self.assertEqual(self.take(), "before.png")
        self.assertTrue(os.path.samefile(self.source, self.target))

    def test_it_is_copied_where_it_cannot_be_linked(self) -> None:
        with mock.patch.object(os, "link", side_effect=OSError("not supported")):
            self.take()
        self.assertEqual(self.target.read_bytes(), _OFF_SQUARE)
        self.assertFalse(os.path.samefile(self.source, self.target))

    def test_a_link_at_the_target_is_replaced_never_written_through(self) -> None:
        kept = self.home / "kept.png"
        kept.write_bytes(b"kept")
        self.symlink_or_skip(self.target, kept)
        self.take()
        self.assertEqual(kept.read_bytes(), b"kept")
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(self.target.read_bytes(), _OFF_SQUARE)

    def test_a_source_swapped_while_it_is_linked_is_read_again(self) -> None:
        other = self.home / "other.png"
        other.write_bytes(b"other")
        real = os.link

        def swapped(_source: Path, target: Path) -> None:
            real(other, target)

        with mock.patch.object(os, "link", swapped):
            self.take()
        self.assertEqual(self.target.read_bytes(), _OFF_SQUARE)
        self.assertEqual(other.read_bytes(), b"other")

    def test_a_picture_over_the_limit_is_not_copied(self) -> None:
        with (
            mock.patch.object(os, "link", side_effect=OSError("not supported")),
            mock.patch.object(tf_media, "IMAGE_LIMIT_BYTES", 10),
            self.assertRaises(OSError),
        ):
            self.take()
        self.assertFalse(self.target.exists())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
