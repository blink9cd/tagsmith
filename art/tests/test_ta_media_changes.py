"""Before/after cover snapshots, `undo_media`, and the friendly change lines."""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - beside this module
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sidecar  # noqa: E402 - import follows the src sys.path bootstrap
import ts_accept  # noqa: E402 - import follows the src sys.path bootstrap
import ts_manifest  # noqa: E402 - import follows the src sys.path bootstrap
import ts_prune  # noqa: E402 - import follows the src sys.path bootstrap
from ak_files import write_confirmed  # noqa: E402 - src sys.path bootstrap
from apply_case import _Base  # noqa: E402 - beside this module
from ta_layout import ART_LAYOUT  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import CropKind  # noqa: E402 - import follows the src sys.path bootstrap
from ts_records import Manifest, MediaPair, RunState  # noqa: E402 - src bootstrap

_SQUARE: Final = ApplyOptions(square=True, crop=CropKind.CENTER)
_CANDIDATE: Final = ApplyOptions(cover=ta_plan.CANDIDATE)
_JPEG: Final = "image/jpeg"


class MediaCase(_Base):
    """An album fixture that reads back what its one run recorded."""

    def one_run(self) -> Path:
        """The album's only art run folder."""
        parent = self.album / ".tagsmith-art"
        (run_dir,) = (p for p in parent.iterdir() if not p.name.startswith("."))
        return run_dir

    def manifest(self) -> Manifest:
        """The one run's manifest."""
        return ts_manifest.read_manifest(self.one_run())

    def snapshots(self) -> list[str]:
        """The snapshot files in the run folder, by name."""
        stems = ("before", "after")
        return sorted(
            p.name for p in self.one_run().iterdir() if p.name.startswith(stems)
        )

    def saved(self, relative: str | None) -> bytes:
        """The bytes of the snapshot *relative* names."""
        assert relative is not None
        return (self.one_run() / relative).read_bytes()

    def cover(self, name: str) -> bytes:
        """Track *name*'s first embedded picture."""
        return ta_embed.read_pictures(self.album / name)[0][3]

    def failing_saves(self, prefix: str) -> Any:
        """A patch making each snapshot named *prefix* fail to be written."""

        def write(target: Path, data: bytes) -> None:
            if target.name.startswith(prefix):
                raise OSError("disk full")
            write_confirmed(target, data)

        return mock.patch("ta_media.ak_files.write_confirmed", write)

    def failing_tracks(self, fails: Callable[[str], BaseException | None]) -> Any:
        """A patch of `embed_track` raising what *fails* gives for a track's name."""
        real = ta_embed.embed_track

        def embed(path: Path, *rest: Any) -> Any:
            error = fails(path.name)
            if error is not None:
                raise error
            return real(path, *rest)

        return mock.patch.object(ta_embed, "embed_track", embed)


class ApplyMediaTest(MediaCase):
    """What `apply` saves and records."""

    def test_a_sidecar_backup_is_the_before_picture(self) -> None:
        cover = af.jpeg_bytes(30, 20)
        self._mp3("01.mp3", [(3, _JPEG, cover, "")])
        (self.album / "folder.jpg").write_bytes(cover)
        self.assertFalse(self._apply(_SQUARE).has_errors)
        run = self.manifest()
        self.assertEqual(run.media, MediaPair("sidecar/folder.jpg", "after.jpg"))
        assert run.media is not None
        self.assertEqual(self.saved(run.media.before), cover)
        self.assertEqual(self.saved(run.media.after), self.cover("01.mp3"))
        self.assertEqual(self.snapshots(), ["after.jpg"])
        assert run.tracks[0].after is not None
        self.assertEqual(run.tracks[0].after.changes, ("cover replaced",))
        self.assertEqual(run.notes, ())

    def test_an_embedded_only_cover_is_saved_as_before(self) -> None:
        cover = af.noise_jpeg_bytes(64, 64)
        self._mp3("01.mp3", [(3, _JPEG, cover, "")])
        rules = ArtRules(min_px=16, max_px=32)
        ta_apply.apply_album_art(
            self.album, rules, ApplyOptions(shrink=True), self.wiring, dry_run=False
        )
        media = self.manifest().media
        self.assertEqual(media, MediaPair("before.jpg", "after.jpg"))
        assert media is not None
        self.assertEqual(self.saved(media.before), cover)
        self.assertEqual(self.saved(media.after), self.cover("01.mp3"))

    def test_an_added_cover_has_no_before(self) -> None:
        self._mp3("01.mp3", [])
        new = Path(self._tmp.name) / "new.jpg"
        new.write_bytes(af.jpeg_bytes(40, 40))
        self._apply(ApplyOptions(cover=str(new)))
        run = self.manifest()
        self.assertEqual(run.media, MediaPair(None, "after.jpg"))
        assert run.tracks[0].after is not None
        self.assertEqual(run.tracks[0].after.changes, ("cover added",))

    def test_a_strip_is_worded_and_its_format_named(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        self._apply()
        run = self.manifest()
        self.assertEqual(run.media, MediaPair("before.png", "after.png"))
        assert run.tracks[0].after is not None
        self.assertEqual(run.tracks[0].after.changes, ("cover metadata stripped",))
        self.assertEqual(
            run.tracks[0].after.consistency_changes, ("metadata stripped",)
        )

    def test_without_a_sidecar_write_after_is_the_tracks_new_cover(self) -> None:
        self._mp3("01.mp3", [(3, "image/png", af.png_bytes(32, 32, text="x"), "")])
        (self.album / "folder.jpg").write_bytes(af.jpeg_bytes(32, 32))
        self._apply()
        run = self.manifest()
        self.assertEqual(run.media, MediaPair("before.png", "after.png"))
        assert run.media is not None
        self.assertEqual(self.saved(run.media.after), self.cover("01.mp3"))

    def test_a_cover_of_an_unknown_format_is_still_kept(self) -> None:
        self._mp3("01.mp3", [(3, "image/gif", b"GIF89a-not-ours", "")])
        self._propose(af.jpeg_bytes(40, 40))
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        self.assertEqual(self.manifest().media, MediaPair("before.bin", "after.jpg"))

    def test_a_created_sidecar_alone_is_a_note(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        self._mp3("01.mp3", [(3, _JPEG, cover, "")])
        self._apply()
        run = self.manifest()
        self.assertEqual(run.notes, ("Created folder.jpg",))
        self.assertEqual(run.media, MediaPair("before.jpg", "after.jpg"))

    def test_an_updated_sidecar_alone_is_a_note(self) -> None:
        cover = af.jpeg_bytes(32, 32)
        self._mp3("01.mp3", [(3, _JPEG, cover, "")])
        (self.album / "Folder.jpg").write_bytes(af.jpeg_bytes(8, 8))
        self._apply(ApplyOptions(cover=ta_plan.COMMON))
        run = self.manifest()
        self.assertEqual(run.notes, ("Updated folder.jpg",))
        self.assertEqual(run.media, MediaPair("sidecar/Folder.jpg", "after.jpg"))


class ApplySafetyTest(MediaCase):
    """A snapshot never costs an album a half-written run."""

    def setUp(self) -> None:
        """Two tracks whose shared cover has metadata to strip."""
        super().setUp()
        for name in ("01.mp3", "02.mp3"):
            picture = (3, "image/png", af.png_bytes(32, 32, text="x"), "")
            self._mp3(name, [picture])

    def test_a_failed_snapshot_stops_the_run_before_any_track(self) -> None:
        before = self._snapshot()
        for prefix in ("before", "after"):
            with self.subTest(prefix), self.failing_saves(prefix):
                report = self._apply()
                self.assertIn("disk full", report.record_error or "")
                self.assertEqual(report.not_reached, ("01.mp3", "02.mp3"))
                self.assertEqual(self._snapshot(), before)

    def test_both_snapshots_are_on_disk_before_the_first_track(self) -> None:
        seen: list[list[str]] = []

        def look(_name: str) -> None:
            seen.append(self.snapshots())

        with self.failing_tracks(look):
            self._apply()
        self.assertEqual(seen, [["after.png", "before.png"]] * 2)

    def test_an_interrupted_run_records_what_it_had_changed(self) -> None:
        def interrupt(name: str) -> BaseException | None:
            return KeyboardInterrupt() if name == "02.mp3" else None

        with self.failing_tracks(interrupt):
            self.assertTrue(self._apply().interrupted)
        run = self.manifest()
        self.assertEqual(run.state, "backed_up")
        self.assertEqual(run.media, MediaPair("before.png", "after.png"))
        self.assertEqual(run.notes, ())

    def test_a_run_whose_every_track_fails_records_no_media(self) -> None:
        before = self._snapshot()
        with self.failing_tracks(lambda _name: OSError("denied")):
            self.assertTrue(self._apply().has_errors)
        run = self.manifest()
        self.assertIsNone(run.media)
        self.assertEqual(run.notes, ())
        self.assertEqual(self._snapshot(), before)

    def test_a_failed_sidecar_write_claims_no_note(self) -> None:
        self._apply()  # strips both tracks and writes folder.png
        (self.album / "folder.png").unlink()
        self.wiring = ta_apply.ApplyWiring(
            self.wiring.acquire_lock,
            lambda: datetime(2026, 12, 15, tzinfo=UTC),
            self.wiring.run,
            self.wiring.which,
        )
        with mock.patch.object(
            ta_sidecar, "write_sidecars", side_effect=OSError("denied")
        ):
            report = self._apply()
        self.assertIsNotNone(report.sidecar_error)
        run_dir = self.album / ".tagsmith-art" / str(report.run_id)
        run = ts_manifest.read_manifest(run_dir)
        self.assertEqual((run.media, run.notes), (None, ()))

    def test_a_dry_run_writes_nothing(self) -> None:
        self._apply(dry_run=True)
        self.assertFalse((self.album / ".tagsmith-art").exists())

    def test_prune_and_accept_take_runs_holding_snapshots(self) -> None:
        self._apply()
        run_dir = self.one_run()
        for path in ("before-undo.jpg", "after-undo.jpg"):
            (run_dir / path).write_bytes(b"x")
        report = ts_accept.accept_album(
            self.album,
            dry_run=True,
            acquire_lock=run_lock.acquire,
            environ={"HOME": self._tmp.name},
            now=datetime(2026, 12, 15, tzinfo=UTC),
            layout=ART_LAYOUT,
        )
        self.assertEqual((report.runs, report.refusals), ((run_dir.name,), ()))
        run = ts_manifest.read_manifest(run_dir)
        ts_manifest.write_manifest(
            run_dir, dataclasses.replace(run, state=RunState.UNDONE)
        )
        ts_prune.prune_album(
            self.album,
            dry_run=False,
            acquire_lock=run_lock.acquire,
            layout=ART_LAYOUT,
        )
        self.assertFalse(run_dir.exists())
