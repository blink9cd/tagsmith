"""Tests for the cross-half run check: `ts_peer_runs` and the undo refusal."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from hypothesis import given, settings
from hypothesis import strategies as st

settings.register_profile("tagsmith_ts_peer_runs", derandomize=True, deadline=None)
settings.load_profile("tagsmith_ts_peer_runs")

_HERE = Path(__file__).resolve().parent
_ALBUM_DIR = _HERE.parent
sys.path[:0] = [str(_ALBUM_DIR), str(_ALBUM_DIR / "src"), str(_HERE)]

import album as album_cli  # noqa: E402 - import follows path bootstrap
import ak_accept  # noqa: E402 - import follows path bootstrap
import ak_exit  # noqa: E402 - import follows path bootstrap
import mp3_fixtures as mf  # noqa: E402 - beside this module
import run_fixtures as rf  # noqa: E402 - beside this module
import run_lock  # noqa: E402 - import follows path bootstrap
import ts_layout as tl  # noqa: E402 - import follows path bootstrap
import ts_modes as tmod  # noqa: E402 - import follows path bootstrap
import ts_peer_runs as tp  # noqa: E402 - import follows path bootstrap
import ts_undo_state  # noqa: E402 - import follows path bootstrap
from ts_errors import PeerRunNewerError  # noqa: E402 - import follows path bootstrap
from ts_records import ManifestTrack, RunState  # noqa: E402 - path bootstrap

#: The tag run's start time; its run id is `_TAG_RUN`.
_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
_TAG_RUN = "20261214T100000Z"


def _make_art_run(album: Path, run_id: str) -> None:
    """Create a minimal art run folder (a folder holding a manifest) named *run_id*.

    Its manifest is unreadable, which still counts as a run that blocks an undo.
    """
    run = album / tl.ART_RUN_FOLDER_NAME / run_id
    run.mkdir(parents=True)
    (run / "manifest.json").write_text("{}", encoding="utf-8", newline="\n")


def _write_state(album: Path, folder: str, run_id: str, state: RunState) -> None:
    """Write a real, readable manifest in *state* for run *run_id* under *folder*.

    It holds one track not yet undone, so only its state says whether it is undone.
    """
    rf.write_run(album, folder, run_id, state)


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


class NewerPeerRunsTest(unittest.TestCase):
    """`newer_peer_runs` orders runs by the kit's run order, never by string."""

    def test_no_peer_folder_means_no_newer_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            self.assertEqual(
                tp.newer_peer_runs(album, _TAG_RUN, tl.ART_PEER_LAYOUT), ()
            )

    def test_lists_only_newer_runs_oldest_first_with_numeric_suffixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            for run_id in (
                "20261214T095959Z",
                _TAG_RUN,
                f"{_TAG_RUN[:-1]}Z-10",
                f"{_TAG_RUN}-2",
                "20261214T110000Z",
            ):
                _make_art_run(album, run_id)
            self.assertEqual(
                tp.newer_peer_runs(album, _TAG_RUN, tl.ART_PEER_LAYOUT),
                (f"{_TAG_RUN}-2", f"{_TAG_RUN}-10", "20261214T110000Z"),
            )

    def test_an_unreadable_run_id_has_no_order_so_nothing_is_newer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            _make_art_run(album, "20261214T110000Z")
            self.assertEqual(
                tp.newer_peer_runs(album, "not-a-run", tl.ART_PEER_LAYOUT), ()
            )

    def test_the_art_half_reads_the_tag_runs_the_other_way_round(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            run = album / tl.RUN_FOLDER_NAME / "20261214T120000Z"
            run.mkdir(parents=True)
            (run / "manifest.json").write_text("{}", encoding="utf-8", newline="\n")
            self.assertEqual(
                tp.newer_peer_runs(album, "20261214T110000Z", tl.TAGSMITH_LAYOUT),
                ("20261214T120000Z",),
            )

    def test_an_undone_peer_run_is_not_newer_but_a_complete_one_is(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            folder = tl.ART_RUN_FOLDER_NAME
            _write_state(album, folder, "20261214T110000Z", RunState.UNDONE)
            _write_state(album, folder, "20261214T120000Z", RunState.COMPLETE)
            _write_state(album, folder, "20261214T130000Z", RunState.BACKED_UP)
            self.assertEqual(
                tp.newer_peer_runs(album, _TAG_RUN, tl.ART_PEER_LAYOUT),
                ("20261214T120000Z", "20261214T130000Z"),
            )

    def test_a_linked_peer_run_folder_is_ignored_never_followed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album, outside = root / "album", root / "outside"
            album.mkdir()
            _make_art_run(outside, "20261214T110000Z")
            _symlink_or_skip(
                self,
                album / tl.ART_RUN_FOLDER_NAME,
                outside / tl.ART_RUN_FOLDER_NAME,
                target_is_directory=True,
            )
            self.assertEqual(
                tp.newer_peer_runs(album, _TAG_RUN, tl.ART_PEER_LAYOUT), ()
            )

    def test_refuse_names_the_peer_folder_and_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            _make_art_run(album, "20261214T110000Z")
            with self.assertRaises(PeerRunNewerError) as raised:
                tp.refuse_if_peer_newer(album, _TAG_RUN, tl.ART_PEER_LAYOUT)
            message = str(raised.exception)
            self.assertIn("20261214T110000Z", message)
            self.assertIn(tl.ART_RUN_FOLDER_NAME, message)
            tp.refuse_if_peer_newer(album, "20261214T120000Z", tl.ART_PEER_LAYOUT)

    def test_the_art_folder_name_is_the_documented_contract(self) -> None:
        self.assertEqual(tl.ART_RUN_FOLDER_NAME, ".tagsmith-art")

    def test_undo_next_picks_newest_across_tags_art_and_identify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            tags_id = "20261214T100000Z"
            art_id = "20261214T110000Z"
            identify_id = "20261214T120000Z"
            _write_state(album, tl.RUN_FOLDER_NAME, tags_id, RunState.COMPLETE)
            _write_state(album, tl.ART_RUN_FOLDER_NAME, art_id, RunState.COMPLETE)
            _write_state(
                album, tl.IDENTIFY_RUN_FOLDER_NAME, identify_id, RunState.COMPLETE
            )
            self.assertEqual(
                tl.IDENTIFY_PEER_LAYOUT.run_folder_name, ".tagsmith-identify"
            )
            self.assertEqual(
                tl.IDENTIFY_PEER_LAYOUT.lock_folder_name, tl.RUN_FOLDER_NAME
            )
            self.assertIn(tl.IDENTIFY_RUN_FOLDER_NAME, tl.TAGSMITH_LAYOUT.lock_sharers)
            self.assertEqual(ts_undo_state.undo_next(album), "identify")
            self.assertEqual(
                ts_undo_state.undo_state_counts(album),
                (
                    ("undo tags", 0),
                    ("undo art", 0),
                    (ts_undo_state.UNDO_IDENTIFY_FIELD, 1),
                ),
            )
            with self.assertRaises(PeerRunNewerError) as tags_err:
                tp.refuse_if_peer_newer(
                    album, tags_id, tl.ART_PEER_LAYOUT, tl.IDENTIFY_PEER_LAYOUT
                )
            self.assertIn(tl.ART_RUN_FOLDER_NAME, str(tags_err.exception))
            self.assertIn(art_id, str(tags_err.exception))
            self.assertIn(tl.IDENTIFY_RUN_FOLDER_NAME, str(tags_err.exception))
            self.assertIn(identify_id, str(tags_err.exception))
            with self.assertRaises(PeerRunNewerError) as art_err:
                tp.refuse_if_peer_newer(
                    album, art_id, tl.TAGSMITH_LAYOUT, tl.IDENTIFY_PEER_LAYOUT
                )
            self.assertIn(tl.IDENTIFY_RUN_FOLDER_NAME, str(art_err.exception))
            self.assertIn(identify_id, str(art_err.exception))
            tp.refuse_if_peer_newer(
                album, identify_id, tl.TAGSMITH_LAYOUT, tl.ART_PEER_LAYOUT
            )

            _write_state(
                album, tl.IDENTIFY_RUN_FOLDER_NAME, identify_id, RunState.UNDONE
            )
            self.assertEqual(ts_undo_state.undo_next(album), "art")
            self.assertEqual(
                ts_undo_state.undo_state_counts(album),
                (("undo tags", 0), ("undo art", 1)),
            )


class IsFullyUndoneTest(unittest.TestCase):
    """`is_fully_undone`: nothing left to revert, in the manifest or the sidecar record."""

    def setUp(self) -> None:
        """Make an empty album folder, removed after the test."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.album = Path(tmp.name)

    def _art_run(self, state: RunState, tracks: tuple[ManifestTrack, ...]) -> Path:
        """Write one art run in *state* holding *tracks*."""
        return rf.art_run(self.album, "20261215T100005Z", state, tracks)

    def test_an_undone_state_is_undone(self) -> None:
        self.assertTrue(
            tp.is_fully_undone(self._art_run(RunState.UNDONE, (rf.PENDING_TRACK,)))
        )

    def test_a_track_left_to_revert_keeps_the_run_pending(self) -> None:
        tracks = (rf.UNDONE_TRACK, rf.PENDING_TRACK)
        self.assertFalse(tp.is_fully_undone(self._art_run(RunState.COMPLETE, tracks)))

    def test_every_track_undone_or_clean_is_undone_whatever_the_state(self) -> None:
        tracks = (rf.UNDONE_TRACK, rf.CLEAN_TRACK)
        self.assertTrue(tp.is_fully_undone(self._art_run(RunState.COMPLETE, tracks)))

    def test_an_unreadable_manifest_is_not_undone(self) -> None:
        _make_art_run(self.album, "20261215T100005Z")
        run = self.album / tl.ART_RUN_FOLDER_NAME / "20261215T100005Z"
        self.assertFalse(tp.is_fully_undone(run))

    def test_sidecar_only_run_with_all_entries_undone_is_undone(self) -> None:
        run = rf.art_run(self.album, "20261215T100005Z", RunState.COMPLETE, tracks=())
        rf.write_sidecar(run, [{"name": "folder.jpg", "undone": True}])
        self.assertTrue(tp.is_fully_undone(run))

    def test_pending_sidecar_entry_keeps_run_pending(self) -> None:
        run = rf.art_run(self.album, "20261215T100005Z", RunState.UNDONE)
        rf.write_sidecar(run, [{"name": "folder.jpg", "undone": False}])
        self.assertFalse(tp.is_fully_undone(run))

    def test_a_sidecar_record_that_cannot_be_read_keeps_the_run_pending(self) -> None:
        for text in (
            "{not json",
            '{"schema": 1}',
            '{"schema": 1, "entries": {"undone": true}}',
            '{"schema": 1, "entries": ["folder.jpg"]}',
            '{"schema": 1, "entries": [{"name": "folder.jpg", "undone": 1}]}',
            '{"schema": 1, "entries": [{"name": "folder.jpg"}]}',
            '{"schema": 2, "entries": [{"name": "folder.jpg", "undone": true}]}',
            '{"schema": true, "entries": [{"name": "folder.jpg", "undone": true}]}',
            '{"schema": 1.0, "entries": [{"name": "folder.jpg", "undone": true}]}',
            '{"entries": [{"name": "folder.jpg", "undone": true}]}',
            "[]",
            "[" * 100_000,
        ):
            with self.subTest(text=text[:40]):
                run = self._art_run(RunState.UNDONE, ())
                rf.write_sidecar_bytes(run, text)
                self.assertFalse(tp.is_fully_undone(run))

    def test_an_oversized_sidecar_record_keeps_the_run_pending(self) -> None:
        run = self._art_run(RunState.UNDONE, ())
        rf.write_sidecar(run, [{"name": "folder.jpg", "undone": True}])
        with mock.patch.object(tp, "MAX_SIDECAR_RECORD_BYTES", 8):
            self.assertFalse(tp.is_fully_undone(run))

    def test_a_linked_sidecar_record_is_never_read_through(self) -> None:
        run = self._art_run(RunState.UNDONE, ())
        elsewhere = self.album / "elsewhere.json"
        elsewhere.write_text(
            '{"schema": 1, "entries": []}', encoding="utf-8", newline="\n"
        )
        _symlink_or_skip(self, run / rf.SIDECAR_RECORD, elsewhere)
        self.assertFalse(tp.is_fully_undone(run))

    def test_an_empty_sidecar_record_is_undone(self) -> None:
        run = self._art_run(RunState.UNDONE, ())
        rf.write_sidecar(run, [])
        self.assertTrue(tp.is_fully_undone(run))

    def test_the_sidecar_record_name_is_the_art_halfs(self) -> None:
        self.assertEqual(tp.SIDECAR_RECORD, rf.SIDECAR_RECORD)

    def test_newer_peer_runs_passes_over_a_run_whose_tracks_are_all_undone(
        self,
    ) -> None:
        rf.art_run(
            self.album, "20261215T100005Z", RunState.COMPLETE, (rf.UNDONE_TRACK,)
        )
        self.assertEqual(
            tp.newer_peer_runs(self.album, "20261215T100000Z", tl.ART_PEER_LAYOUT), ()
        )

    def test_newer_peer_runs_names_a_run_with_a_pending_sidecar(self) -> None:
        run = rf.art_run(self.album, "20261215T100005Z", RunState.UNDONE)
        rf.write_sidecar(run, [{"name": "folder.jpg", "undone": False}])
        self.assertEqual(
            tp.newer_peer_runs(self.album, "20261215T100000Z", tl.ART_PEER_LAYOUT),
            ("20261215T100005Z",),
        )

    @given(st.binary(max_size=512))
    def test_fuzz_sidecar_record_undone(self, data: bytes) -> None:
        self.assertIsInstance(tp.sidecar_record_undone(data), bool)


class UndoRefusesNewerArtRunTest(unittest.TestCase):
    """Tag undo never silently reverts a later art run."""

    def _apply(self, root: Path) -> tuple[Path, Path, bytes, tmod.Wiring]:
        album = root / "album"
        original = mf.write_mp3(album / "01.mp3", {"TIT2": "One", "TENC": "Enc"})
        rules = root / "rules.toml"
        rules.write_text(
            'schema = 1\n[fields]\nremove = ["TENC"]\n', encoding="utf-8", newline="\n"
        )
        home = root / "home"
        home.mkdir()
        wiring = tmod.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ={
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home),
                "XDG_STATE_HOME": str(root / "state"),
            },
        )
        before = original.read_bytes()
        code = _cli(
            ["--album", str(album), "--mode", "apply", "--rules", str(rules)], wiring
        )[0]
        self.assertEqual(code, ak_exit.EXIT_OK)
        return album, original, before, wiring

    def test_refuses_naming_the_newer_art_runs_and_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album, track, _before, wiring = self._apply(Path(tmp))
            _make_art_run(album, "20261214T110000Z")
            applied = track.read_bytes()
            code, _out, err = _cli(["--album", str(album), "--mode", "undo"], wiring)
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            self.assertIn("20261214T110000Z", err)
            self.assertIn(".tagsmith-art", err)
            self.assertEqual(track.read_bytes(), applied)

    def test_undoes_once_the_newer_art_run_is_undone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album, track, before, wiring = self._apply(Path(tmp))
            folder, run_id = tl.ART_RUN_FOLDER_NAME, "20261214T110000Z"
            _write_state(album, folder, run_id, RunState.COMPLETE)
            code = _cli(["--album", str(album), "--mode", "undo"], wiring)[0]
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            _write_state(album, folder, run_id, RunState.UNDONE)
            code = _cli(["--album", str(album), "--mode", "undo"], wiring)[0]
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(track.read_bytes(), before)

    def test_undoes_when_the_art_runs_are_older(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album, track, before, wiring = self._apply(Path(tmp))
            _make_art_run(album, "20261214T090000Z")
            code, _out, _err = _cli(["--album", str(album), "--mode", "undo"], wiring)
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(track.read_bytes(), before)

    def test_accept_keeps_the_shared_lock_while_the_art_half_has_runs(self) -> None:
        self.assertIn(tl.ART_RUN_FOLDER_NAME, tl.TAGSMITH_LAYOUT.lock_sharers)
        with tempfile.TemporaryDirectory() as tmp:
            album, _track, _before, wiring = self._apply(Path(tmp))
            _make_art_run(album, "20261214T110000Z")
            with (
                mock.patch.object(ak_accept, "RENAMES_HELD_FOLDERS", False),
                # POSIX keeps a shared lock always, before it looks for a sharer.
                mock.patch.object(ak_accept, "_KEEP_SHARED_LOCK", False),
            ):
                code = _cli(["--album", str(album), "--mode", "accept"], wiring)[0]
            self.assertEqual(code, ak_exit.EXIT_OK)
            lock_folder = album / tl.RUN_FOLDER_NAME
            self.assertEqual(sorted(p.name for p in lock_folder.iterdir()), ["lock"])

    def test_refuses_when_a_newer_identify_run_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album, track, _before, wiring = self._apply(Path(tmp))
            _write_state(
                album,
                tl.IDENTIFY_RUN_FOLDER_NAME,
                "20261214T110000Z",
                RunState.COMPLETE,
            )
            applied = track.read_bytes()
            code, _out, err = _cli(["--album", str(album), "--mode", "undo"], wiring)
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            self.assertIn("20261214T110000Z", err)
            self.assertIn(".tagsmith-identify", err)
            self.assertEqual(track.read_bytes(), applied)

    def test_refuses_when_a_newer_health_genre_run_is_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album, track, before, wiring = self._apply(Path(tmp))
            genre_run = album / ".tagsmith-health" / "genres" / "20261214T110000Z"
            genre_run.mkdir(parents=True)
            (genre_run / "manifest.json").write_text(
                '{"state": "applied", "tracks": []}', encoding="utf-8", newline="\n"
            )
            applied = track.read_bytes()
            code, _out, err = _cli(["--album", str(album), "--mode", "undo"], wiring)
            self.assertEqual(code, ak_exit.EXIT_CANNOT_RUN)
            self.assertIn("20261214T110000Z", err)
            self.assertIn(".tagsmith-health/genres", err)
            self.assertEqual(track.read_bytes(), applied)
            (genre_run / "manifest.json").write_text(
                '{"state": "undone", "tracks": []}', encoding="utf-8", newline="\n"
            )
            code, _out, _err = _cli(["--album", str(album), "--mode", "undo"], wiring)
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertEqual(track.read_bytes(), before)


def _cli(argv: list[str], wiring: tmod.Wiring) -> tuple[int, str, str]:
    """Run `album.main` capturing stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = album_cli.main(argv, wiring=wiring)
    return code, out.getvalue(), err.getvalue()
