"""Tests for the find sweep: shared pacing, the ledger, stopping, and failures."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import tas_fixtures as fx  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through tas_fixtures
import ak_album  # noqa: E402 - on sys.path through tas_located
import run_lock  # noqa: E402 - on sys.path through tas_located
import ta_find  # noqa: E402 - on sys.path through tas_located
import ta_layout  # noqa: E402 - on sys.path through tas_located
import tas_find  # noqa: E402 - import follows the src sys.path bootstrap
import tas_report  # noqa: E402 - import follows the src sys.path bootstrap
import ak_sweep_base  # noqa: E402 - on sys.path through tas_located
from ak_sweep_run import StopReason  # noqa: E402 - on sys.path through tas_located
from ta_find import FindWiring  # noqa: E402 - on sys.path through tas_located
from ta_rules import ArtRules  # noqa: E402 - on sys.path through tas_located
from ta_sources_config import SourcesConfig  # noqa: E402 - on sys.path
from ta_types import Secret, SourceName  # noqa: E402 - on sys.path through tas_located

_ONLY_DEEZER = SourcesConfig(
    enabled={
        SourceName.APPLE: False,
        SourceName.CAA: False,
        SourceName.DISCOGS: False,
        SourceName.DEEZER: True,
    }
)
_EMPTY = json.dumps({"data": []}).encode()


def _hit(album: str) -> bytes:
    row = {
        "title": album,
        "artist": {"name": "Band"},
        "cover_xl": f"https://img.example/{album}.jpg",
        "nb_tracks": 1,
    }
    return json.dumps({"data": [row]}).encode()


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


class FindSweepCase(fx.LibraryCase):
    """A two-album library with no pictures, a fake Deezer, and a manual clock."""

    def setUp(self) -> None:
        """Build the library, the fake source, and the clock the pacer reads."""
        super().setUp()
        for name in ("A", "B"):
            fx.bare_album(self.library, "Band", name)
        self.clock = [0.0]
        self.slept: list[float] = []
        self.fetch = af.FakeFetch({"https://api.deezer.com/": _EMPTY})

    def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock[0] += seconds

    def _run(self, **options: object) -> tas_find.FindSweepReport:
        wiring = FindWiring(
            fetch=self.fetch,
            run=lambda *_a: b"",
            which=lambda _n: None,
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            version="0.0.0",
        )
        return tas_find.run_find_sweep(
            self.library,
            ArtRules(min_px=16),
            _ONLY_DEEZER,
            wiring,
            tas_find.FindSweepOptions(
                environ=self.env,
                clock=lambda: self.clock[0],
                sleep=self._sleep,
                **options,  # type: ignore[arg-type]  # keyword options under test
            ),
        )


class FindSweepTest(FindSweepCase):
    def test_one_pacer_spaces_requests_to_a_host_across_albums(self) -> None:
        report = self._run()
        self.assertEqual(report.visited, 2)
        self.assertEqual(len(self.fetch.calls), 2)
        self.assertEqual(self.slept, [0.2])
        self.assertEqual(report.nothing_found, 2)

    def test_a_second_run_skips_albums_the_ledger_holds(self) -> None:
        self._run()
        again = self._run()
        self.assertEqual((again.visited, again.skipped), (0, 2))
        self.assertEqual(self._run(restart=True).visited, 2)

    def test_limit_stops_early(self) -> None:
        report = self._run(limit=1)
        self.assertEqual(report.visited, 1)
        self.assertIs(report.stop, StopReason.LIMIT)
        self.assertEqual(report.remaining, 1)

    def test_pause_seconds_waits_between_visited_albums_only(self) -> None:
        self._run(pause_seconds=5.0)
        self.assertEqual(self.slept.count(5.0), 1)

    def test_a_clean_album_is_not_searched(self) -> None:
        fx.clean_album(self.library, "Band", "C")
        report = self._run()
        self.assertEqual((report.visited, report.not_needed), (3, 1))
        self.assertEqual(len(self.fetch.calls), 2)

    def test_a_proposal_is_counted_and_listed_as_pending(self) -> None:
        self.fetch = af.FakeFetch(
            {
                "https://api.deezer.com/": _hit("A"),
                "https://img.example/A.jpg": af.jpeg_bytes(32, 32),
            }
        )
        report = self._run(limit=1)
        self.assertEqual(report.proposed, 1)
        (pending,) = report.pending
        self.assertEqual(pending.album, "Band/A")
        self.assertEqual((pending.source, pending.width), ("deezer", 32))
        self.assertIsNone(pending.error)

    def test_a_malformed_proposal_is_listed_with_its_error(self) -> None:
        folder = ta_layout.proposal_dir(self.library / "Band" / "B")
        folder.mkdir(parents=True)
        (folder / "proposal.json").write_text("{", encoding="utf-8", newline="\n")
        (pending,) = self._run().pending
        self.assertEqual(pending.album, "Band/B")
        assert pending.error is not None
        self.assertIn("malformed", pending.error)

    def test_a_proposal_folder_without_a_record_is_not_pending(self) -> None:
        ta_layout.proposal_dir(self.library / "Band" / "A").mkdir(parents=True)
        self.assertEqual(self._run().pending, ())

    def test_a_linked_album_s_proposal_is_not_read(self) -> None:
        outside = self.root / "Elsewhere"
        ta_layout.proposal_dir(fx.bare_album(outside, "Band", "Z")).mkdir(parents=True)
        _symlink_or_skip(self, self.library / "Linked", outside / "Band")
        seen: list[str] = []
        self.assertEqual(tas_find.pending_proposals(self.library, seen.append), ())
        self.assertEqual(len(seen), 1)
        self.assertIn("Linked/Z", seen[0])

    def test_an_album_that_cannot_be_reached_has_no_pending_proposal(self) -> None:
        """Before Python 3.14 `Path.is_dir` raises there, which ended the sweep."""
        with (
            mock.patch.object(
                tas_find.ts_sweep_links,
                "albums_and_links",
                return_value=[self.library / "Band" / "A"],
            ),
            mock.patch.object(Path, "is_dir", side_effect=PermissionError),
        ):
            self.assertEqual(tas_find.pending_proposals(self.library), ())

    def test_ctrl_c_while_recording_finishes_the_record_then_stops(self) -> None:
        real = tas_find.ts_sweep_ledger.append_record
        calls: list[int] = []

        def cut_once(path: Path, record: object) -> None:
            calls.append(1)
            if len(calls) == 1:
                raise KeyboardInterrupt
            real(path, record)  # type: ignore[arg-type]

        with mock.patch.object(tas_find.ts_sweep_ledger, "append_record", cut_once):
            report = self._run()
        self.assertEqual((report.stop, report.visited), (StopReason.INTERRUPTED, 1))
        self.assertEqual(self._run().skipped, 1)

    def test_ctrl_c_during_the_pause_stops_with_the_report_intact(self) -> None:
        def cut(seconds: float) -> None:
            if seconds == 5.0:
                raise KeyboardInterrupt
            self._sleep(seconds)

        self._sleep = cut  # type: ignore[method-assign]  # the pause is the seam
        report = self._run(pause_seconds=5.0)
        self.assertEqual((report.stop, report.visited), (StopReason.INTERRUPTED, 1))
        self.assertEqual(report.remaining, 1)
        self.assertIn("interrupted", tas_report.format_find_text(report, prog="p"))

    def test_a_failing_discogs_fetch_never_prints_the_token(self) -> None:
        token = "tok-must-never-print"
        config = SourcesConfig(
            enabled={s: s is SourceName.DISCOGS for s in SourceName},
            discogs_token=Secret(token),
        )
        quoted = OSError(f"Authorization: Discogs token={token}")
        self.fetch = af.FakeFetch({"https://api.discogs.com/": quoted})
        wiring = FindWiring(
            fetch=self.fetch,
            run=lambda *_a: b"",
            which=lambda _n: None,
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            version="0.0.0",
        )
        report = tas_find.run_find_sweep(
            self.library,
            ArtRules(min_px=16),
            config,
            wiring,
            tas_find.FindSweepOptions(environ=self.env, sleep=lambda _s: None),
        )
        shown = (
            tas_report.format_find_text(report, prog="p")
            + tas_report.format_find_json(report)
            + repr(report)
        )
        self.assertTrue(self.fetch.calls)
        self.assertNotIn(token, shown)

    def test_an_album_that_fails_is_reported_and_the_sweep_goes_on(self) -> None:
        real = ta_find.find_album

        def flaky(album: Path, *args: object, **kwargs: object) -> object:
            if album.name == "A":
                raise ak_album.LockHeldError("another run holds the album")
            return real(album, *args, **kwargs)  # type: ignore[arg-type]

        with mock.patch.object(tas_find.ta_find, "find_album", flaky):
            report = self._run()
        self.assertEqual((report.visited, report.nothing_found), (2, 1))
        (error,) = report.errors
        self.assertTrue(error.startswith("Band/A: "), error)
        self.assertTrue(report.has_errors)

    def test_a_failed_album_is_tried_again_on_the_next_run(self) -> None:
        empty = self.library / "Band" / "Empty"
        empty.mkdir()
        first = self._run()
        self.assertEqual(len(first.errors), 1)
        self.assertEqual(self._run().skipped, 2)
        self.assertEqual(len(self._run().errors), 1)

    def test_an_album_without_tags_to_ask_with_is_an_error(self) -> None:
        af.write_mp3_with_pictures(self.library / "Band" / "C" / "01.mp3", [])
        report = self._run()
        self.assertEqual(len(report.errors), 1)
        self.assertIn("album artist", report.errors[0])

    def test_stop_after_ends_on_consecutive_failures(self) -> None:
        for name in ("X", "Y", "Z"):
            (self.library / "Band" / name).mkdir()
        report = self._run(stop_after=2)
        self.assertIs(report.stop, StopReason.REFUSALS)
        self.assertEqual(len(report.errors), 2)

    def test_a_link_inside_the_library_is_skipped(self) -> None:
        outside = self.root / "Elsewhere"
        fx.bare_album(outside, "Band", "Z")
        _symlink_or_skip(self, self.library / "Linked", outside / "Band")
        report = self._run()
        self.assertEqual((report.visited, report.linked), (2, 1))

    def test_ctrl_c_stops_and_records_nothing_for_the_cut_album(self) -> None:
        with mock.patch.object(
            tas_find.ta_find, "find_album", side_effect=KeyboardInterrupt
        ):
            report = self._run()
        self.assertIs(report.stop, StopReason.INTERRUPTED)
        self.assertEqual(report.visited, 0)
        self.assertEqual(self._run().skipped, 0)

    def test_an_unwritable_ledger_stops_the_sweep(self) -> None:
        with mock.patch.object(
            tas_find.ts_sweep_ledger, "append_record", side_effect=OSError("disk")
        ):
            report = self._run()
        self.assertIs(report.stop, StopReason.LEDGER)
        self.assertEqual(report.visited, 1)

    def test_a_held_sweep_lock_is_refused(self) -> None:
        ledger = tas_find.tas_ledger.find_ledger_path(self.library, self.env)
        with (
            ak_sweep_base.held(ak_sweep_base.lock_path(ledger)),
            self.assertRaises(ak_sweep_base.SweepLockError),
        ):
            self._run()

    def test_each_album_line_carries_elapsed_then_an_estimate(self) -> None:
        for name in ("C", "D"):
            fx.bare_album(self.library, "Band", name)
        outside = self.root / "Elsewhere"
        fx.bare_album(outside, "Band", "Z")
        _symlink_or_skip(self, self.library / "Aaa", outside / "Band")
        search = tas_find.ta_find.find_album

        def _a_minute_each(*args: object) -> ta_find.FindReport:
            report = search(*args)  # type: ignore[arg-type]  # find_album's own args
            self.clock[0] += 60.0
            return report

        lines: list[str] = []
        with mock.patch.object(
            tas_find.ta_find, "find_album", side_effect=_a_minute_each
        ):
            self._run(progress=lines.append)
        self.assertEqual(
            [line for line in lines if line.startswith("[")],
            [
                "[2/5] Band/A · 0s elapsed",
                "[3/5] Band/B · 1m elapsed",
                "[4/5] Band/C · 2m elapsed",
                "[5/5] Band/D · 3m elapsed · about 1m left",
            ],
        )

    def test_ledger_problems_are_reported_not_fatal(self) -> None:
        ledger = tas_find.tas_ledger.find_ledger_path(self.library, self.env)
        ledger.parent.mkdir(parents=True)
        ledger.write_text("not json\n", encoding="utf-8", newline="\n")
        report = self._run()
        self.assertEqual(len(report.ledger_problems), 1)
        self.assertEqual(report.visited, 2)


class FindSweepReportTest(FindSweepCase):
    def test_text_lists_each_pending_album_and_the_counts(self) -> None:
        self.fetch = af.FakeFetch(
            {
                "https://api.deezer.com/": _hit("A"),
                "https://img.example/A.jpg": af.jpeg_bytes(32, 32),
            }
        )
        text = tas_report.format_find_text(self._run(), prog="art-sweep")
        self.assertIn("Band/A", text)
        self.assertIn("tagsmith art --album", text)
        self.assertIn("proposed", text)

    def test_text_with_nothing_pending_says_so(self) -> None:
        text = tas_report.format_find_text(self._run(), prog="art-sweep")
        self.assertIn("no pending proposals", text)

    def test_text_shows_an_unreadable_proposal_as_its_error(self) -> None:
        folder = ta_layout.proposal_dir(self.library / "Band" / "B")
        folder.mkdir(parents=True)
        (folder / "proposal.json").write_text("{", encoding="utf-8", newline="\n")
        text = tas_report.format_find_text(self._run(), prog="art-sweep")
        self.assertIn("malformed", text)

    def test_text_marks_a_proposal_under_the_minimum(self) -> None:
        self.fetch = af.FakeFetch(
            {
                "https://api.deezer.com/": _hit("A"),
                "https://img.example/A.jpg": af.jpeg_bytes(20, 20),
            }
        )
        wiring = FindWiring(
            fetch=self.fetch,
            run=lambda *_a: b"",
            which=lambda _n: None,
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            version="0.0.0",
        )
        report = tas_find.run_find_sweep(
            self.library,
            ArtRules(min_px=1000),
            _ONLY_DEEZER,
            wiring,
            tas_find.FindSweepOptions(environ=self.env, limit=1, sleep=lambda _s: None),
        )
        self.assertIn(
            "under the minimum", tas_report.format_find_text(report, prog="art-sweep")
        )

    def test_text_names_each_error(self) -> None:
        (self.library / "Band" / "Empty").mkdir()
        text = tas_report.format_find_text(self._run(), prog="art-sweep")
        self.assertIn("Band/Empty", text)

    def test_json_carries_the_pending_list_and_counts(self) -> None:
        self.fetch = af.FakeFetch(
            {
                "https://api.deezer.com/": _hit("B"),
                "https://img.example/B.jpg": af.jpeg_bytes(32, 32),
            }
        )
        payload = json.loads(tas_report.format_find_json(self._run(limit=2)))
        self.assertEqual(payload["mode"], "find")
        self.assertEqual(payload["visited"], 2)
        self.assertEqual([p["album"] for p in payload["pending"]], ["Band/B"])
        self.assertEqual(payload["stop"], "finished")

    def test_broken_symlink_proposal_dir_is_reported_not_skipped(self) -> None:
        album = self.library / "Band" / "B"
        pdir = ta_layout.proposal_dir(album)
        pdir.parent.mkdir(parents=True, exist_ok=True)
        _symlink_or_skip(
            self, pdir, self.library / "missing_proposal", target_is_directory=True
        )
        pending = tas_find.pending_proposals(self.library)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].album, "Band/B")
        self.assertIsNotNone(pending[0].error)

    def test_pending_proposals_checks_link_before_lexists(self) -> None:
        album = self.library / "Band" / "B"
        notices: list[str] = []
        real_lexists = os.path.lexists

        def guarded_lexists(path: os.PathLike[str] | str) -> bool:
            if Path(path) == ta_layout.proposal_dir(album):
                raise AssertionError("must check linked_now before lexists")
            return real_lexists(path)

        with (
            mock.patch.object(
                tas_find.ak_sweep_run,
                "linked_now",
                side_effect=lambda a, _lib: a == album,
            ),
            mock.patch.object(tas_find.os.path, "lexists", guarded_lexists),
        ):
            pending = tas_find.pending_proposals(self.library, notices.append)
        self.assertEqual(pending, ())
        self.assertTrue(any("Band/B" in n for n in notices))


if __name__ == "__main__":
    unittest.main()
