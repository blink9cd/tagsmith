"""Tests for `tis_find`: shared MusicBrainz pacer, --force, resume, and reports."""

from __future__ import annotations

import itertools
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _SWEEP_ROOT.parent / "album" / "tests"
for _path in (str(_SWEEP_ROOT / "src"), str(_ALBUM_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import tis_located  # noqa: E402, F401 - puts identify, sweep, album, shared libs on path
import ik_clients  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_config  # noqa: E402
import ti_proposal  # noqa: E402
import tis_find  # noqa: E402
import tis_ledger  # noqa: E402
import tis_report  # noqa: E402
import ts_sweep_ledger  # noqa: E402
from ak_sweep_run import StopReason  # noqa: E402
from mutagen.id3 import ID3, TXXX, UFID  # noqa: E402

_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_MBID_1 = "11111111-1111-1111-1111-111111111111"
_MBID_2 = "22222222-2222-2222-2222-222222222222"
_MBID_3 = "33333333-3333-3333-3333-333333333333"
_MBID_4 = "44444444-4444-4444-4444-444444444444"
_REC_1 = "99999999-9999-9999-9999-999999999999"


def _write_album(
    library: Path,
    artist: str,
    album: str,
    *,
    album_mbid: str | None = None,
    recording_mbid: str | None = None,
) -> Path:
    folder = library / artist / album
    path = mf.write_mp3(
        folder / "01.mp3",
        {"TIT2": "Opening", "TPE1": artist, "TALB": album, "TRCK": "1"},
        audio=mf.AUDIO_FRAME * 3,
    )
    if album_mbid is not None and recording_mbid is not None:
        id3 = ID3(path, translate=False, load_v1=False)
        id3.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=[album_mbid]))
        id3.add(
            UFID(owner="http://musicbrainz.org", data=recording_mbid.encode("ascii"))
        )
        id3.save(path, v2_version=4, v23_sep=None)
    return folder


def _release_json(mbid: str, artist: str, album: str) -> bytes:
    payload = {
        "id": mbid,
        "title": album,
        "date": "2024-01-01",
        "country": "US",
        "status": "Official",
        "artist-credit": [
            {
                "name": artist,
                "artist": {
                    "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
                    "name": artist,
                    "sort-name": artist,
                },
            }
        ],
        "release-group": {
            "id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "primary-type": "Album",
            "secondary-types": [],
        },
        "genres": [{"name": "rock", "count": 2}],
        "media": [
            {
                "position": 1,
                "format": "CD",
                "tracks": [
                    {
                        "position": 1,
                        "id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
                        "title": "Opening",
                        "length": 180000,
                        "recording": {
                            "id": _REC_1,
                            "title": "Opening",
                            "length": 180000,
                        },
                        "artist-credit": [
                            {
                                "name": artist,
                                "artist": {
                                    "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
                                    "name": artist,
                                    "sort-name": artist,
                                },
                            }
                        ],
                    }
                ],
            }
        ],
    }
    return json.dumps(payload).encode("utf-8")


class TisFindTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.library = self.root / "Music"
        self.library.mkdir()
        self.env = {
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_find_sweep_shares_single_pacer_across_albums(self) -> None:
        a1 = _write_album(self.library, "Band A", "First")
        a2 = _write_album(self.library, "Band B", "Second")
        a3 = _write_album(self.library, "Band C", "Third")
        a4 = _write_album(
            self.library,
            "Band D",
            "Already Identified",
            album_mbid=_MBID_4,
            recording_mbid=_REC_1,
        )
        mapping = {
            "First": (_MBID_1, "Band A", "First"),
            "Second": (_MBID_2, "Band B", "Second"),
            "Third": (_MBID_3, "Band C", "Third"),
            "Already Identified": (_MBID_4, "Band D", "Already Identified"),
        }

        now = [100.0]
        sleeps: list[float] = []
        request_times: list[float] = []
        requested_urls: list[str] = []

        def fake_clock() -> float:
            return now[0]

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        def fake_fetch(url: str, _timeout: float, _headers: object) -> bytes:
            request_times.append(now[0])
            requested_urls.append(url)
            if "/ws/2/release?" in url:
                for album_name, (mbid, _artist, _title) in mapping.items():
                    if album_name.replace(" ", "+") in url or album_name in url:
                        return json.dumps({"releases": [{"id": mbid}]}).encode("utf-8")
                return json.dumps({"releases": []}).encode("utf-8")
            for mbid, artist, title in mapping.values():
                if f"/ws/2/release/{mbid}" in url:
                    return _release_json(mbid, artist, title)
            raise AssertionError(f"unexpected URL: {url}")

        real_pacer_cls = ik_clients.MusicBrainzPacer
        created: list[object] = []

        def spy_pacer(*args: object, **kwargs: object) -> ik_clients.MusicBrainzPacer:
            instance = real_pacer_cls(*args, **kwargs)  # type: ignore[arg-type]
            created.append(instance)
            return instance

        wiring = tis_find.FindSweepWiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            version="0.1.0",
            fetch_fn=fake_fetch,
        )
        options = tis_find.FindSweepOptions(
            environ=self.env, clock=fake_clock, sleep=fake_sleep
        )
        settings = ti_config.IdentifySettings()

        with mock.patch.object(ik_clients, "MusicBrainzPacer", side_effect=spy_pacer):
            report = tis_find.run_find_sweep(
                self.library, settings, api_key=None, wiring=wiring, options=options
            )

        self.assertEqual(len(created), 1)
        self.assertEqual(report.stop, StopReason.FINISHED)
        self.assertEqual(report.visited, 4)
        self.assertEqual(report.proposed, 3)
        self.assertEqual(report.already_identified, 1)
        self.assertEqual(report.nothing_found, 0)
        self.assertEqual(report.errors, ())
        self.assertEqual(len(request_times), 6)
        self.assertEqual(len(sleeps), 5)
        for prev, curr in itertools.pairwise(request_times):
            self.assertGreaterEqual(curr - prev, ik_clients.MB_MIN_INTERVAL_SECONDS)
        self.assertTrue(all(_MBID_4 not in u for u in requested_urls))
        for folder in (a1, a2, a3):
            self.assertTrue(
                (ti_proposal.proposal_dir(folder) / "proposal.json").is_file()
            )
        self.assertFalse(ti_proposal.proposal_dir(a4).exists())

        ledger = tis_ledger.find_ledger_path(self.library, self.env)
        self.assertTrue(ledger.is_file())
        self.assertTrue(ledger.name.endswith("-find.jsonl"))

        # Second run resumes from the find ledger and visits zero albums.
        request_times.clear()
        sleeps.clear()
        resumed = tis_find.run_find_sweep(
            self.library, settings, api_key=None, wiring=wiring, options=options
        )
        self.assertEqual(resumed.visited, 0)
        self.assertEqual(resumed.skipped, 4)
        self.assertEqual(request_times, [])

        # --force without --restart revisits previously CLEAN albums (not OK ones).
        created.clear()
        forced_opts = tis_find.FindSweepOptions(
            environ=self.env, clock=fake_clock, sleep=fake_sleep, force=True
        )
        with mock.patch.object(ik_clients, "MusicBrainzPacer", side_effect=spy_pacer):
            forced = tis_find.run_find_sweep(
                self.library, settings, api_key=None, wiring=wiring, options=forced_opts
            )
        self.assertEqual((len(created), forced.visited, forced.skipped), (1, 1, 3))
        self.assertEqual((forced.proposed, forced.already_identified), (1, 0))
        self.assertTrue((ti_proposal.proposal_dir(a4) / "proposal.json").is_file())

        # --force + --restart re-searches every album including the consistent one.
        created.clear()
        forced_restart_opts = tis_find.FindSweepOptions(
            environ=self.env,
            clock=fake_clock,
            sleep=fake_sleep,
            force=True,
            restart=True,
        )
        with mock.patch.object(ik_clients, "MusicBrainzPacer", side_effect=spy_pacer):
            forced = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=forced_restart_opts,
            )
        self.assertEqual(len(created), 1)
        self.assertEqual(forced.visited, 4)
        self.assertEqual(forced.proposed, 4)
        self.assertEqual(forced.already_identified, 0)
        self.assertTrue((ti_proposal.proposal_dir(a4) / "proposal.json").is_file())

        text = tis_report.format_find_text(forced, prog="tagsmith identify-sweep")
        self.assertIn("Band D/Already Identified", text)
        doc = json.loads(tis_report.format_find_json(forced))
        self.assertEqual(doc["mode"], "find")
        self.assertEqual(doc["proposed"], 4)

    def test_find_handles_nothing_found_errors_limit_pause_stop_after_and_interrupt(
        self,
    ) -> None:
        _write_album(self.library, "Band A", "Empty Hit")
        _write_album(self.library, "Band B", "Boom")
        _write_album(self.library, "Band C", "Never Reached")
        linked = self.library / "Band A0" / "Linked"
        linked.mkdir(parents=True)
        mf.write_mp3(linked / "01.mp3", {"TIT2": "X"})

        def fetch(url: str, _t: float, _h: object) -> bytes:
            if "Empty+Hit" in url:
                return json.dumps({"releases": []}).encode("utf-8")
            raise OSError("boom")

        wiring = tis_find.FindSweepWiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            version="0.1.0",
            fetch_fn=fetch,
        )
        settings = ti_config.IdentifySettings()
        sleeps: list[float] = []
        progress: list[str] = []
        real_linked = tis_find.ak_sweep_run.linked_now
        with mock.patch.object(
            tis_find.ak_sweep_run,
            "linked_now",
            side_effect=lambda alb, lib: (
                True if alb == linked else real_linked(alb, lib)
            ),
        ):
            report = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=sleeps.append,
                    pause_seconds=2.5,
                    stop_after=1,
                    progress=progress.append,
                ),
            )
        self.assertEqual(report.stop, StopReason.REFUSALS)
        self.assertEqual(report.nothing_found, 1)
        self.assertEqual(len(report.errors), 1)
        self.assertTrue(report.has_errors)
        self.assertIn(2.5, sleeps)
        self.assertEqual(report.remaining, 1)
        self.assertEqual(report.linked, 1)

        # --limit stops after visiting 1 album.
        limited = tis_find.run_find_sweep(
            self.library,
            settings,
            api_key=None,
            wiring=wiring,
            options=tis_find.FindSweepOptions(
                environ=self.env,
                clock=lambda: 0.0,
                sleep=lambda _s: None,
                limit=1,
                restart=True,
            ),
        )
        self.assertEqual(limited.stop, StopReason.LIMIT)
        self.assertEqual(limited.visited, 1)

        # Interrupt during search stops cleanly without recording the album.
        with mock.patch.object(
            tis_find.identify_kit, "identify_album", side_effect=KeyboardInterrupt
        ):
            interrupted = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=lambda _s: None,
                    restart=True,
                ),
            )
        self.assertEqual(interrupted.stop, StopReason.INTERRUPTED)
        self.assertEqual(interrupted.visited, 0)

        # Ledger write error returns StopReason.LEDGER.
        with mock.patch.object(
            ts_sweep_ledger, "append_record", side_effect=OSError("disk full")
        ):
            bad_ledger = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=lambda _s: None,
                    restart=True,
                ),
            )
        self.assertEqual(bad_ledger.stop, StopReason.LEDGER)

        # Late Ctrl-C during ledger append, interrupt during pause, unlistable artist,
        # malformed ledger warning, and empty pending report text.
        ledger = tis_ledger.find_ledger_path(self.library, self.env)
        ledger.write_text("{bad\n", encoding="utf-8", newline="\n")
        locked = self.library / "Locked"
        locked.mkdir()
        real_iterdir = Path.iterdir
        notes: list[str] = []

        def fake_iterdir(path: Path) -> object:
            if path == locked:
                raise PermissionError(13, "denied", str(path))
            return real_iterdir(path)

        with (
            mock.patch.object(Path, "iterdir", fake_iterdir),
            mock.patch.object(
                tis_find.ak_sweep_base,
                "finished_despite_ctrl_c",
                return_value=(None, True),
            ),
        ):
            late = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=lambda _s: None,
                    progress=notes.append,
                ),
            )
        self.assertEqual(late.stop, StopReason.INTERRUPTED)
        self.assertTrue(any("Locked" in n for n in notes))
        self.assertTrue(any("ledger warning" in n for n in notes))

        def boom_sleep(_s: float) -> None:
            raise KeyboardInterrupt

        with mock.patch.object(
            tis_find.identify_kit,
            "identify_album",
            return_value=tis_find.ti_proposal.ik_models.IdentifyResult(
                probes=(), candidates=()
            ),
        ):
            paused = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=boom_sleep,
                    pause_seconds=1.0,
                    restart=True,
                ),
            )
        self.assertEqual(paused.stop, StopReason.INTERRUPTED)
        self.assertIn(
            "no pending proposals", tis_report.format_find_text(paused, prog="p")
        )

        # Verify auto_pick_ready increments when identify_album returns an auto-pick.
        cand = tis_find.ti_proposal.ik_models.ReleaseCandidate(
            mbid=_MBID_1,
            title="Auto",
            artist="Band A",
            track_count=1,
            tracks=(
                tis_find.ti_proposal.ik_models.ReleaseTrack(1, 1, "Opening", "Band A"),
            ),
        )
        with mock.patch.object(
            tis_find.identify_kit,
            "identify_album",
            return_value=tis_find.ti_proposal.ik_models.IdentifyResult(
                probes=(), candidates=(cand,), auto_pick=cand
            ),
        ):
            picked = tis_find.run_find_sweep(
                self.library,
                settings,
                api_key=None,
                wiring=wiring,
                options=tis_find.FindSweepOptions(
                    environ=self.env,
                    clock=lambda: 0.0,
                    sleep=lambda _s: None,
                    limit=1,
                    restart=True,
                ),
            )
        self.assertEqual(picked.auto_pick_ready, 1)


if __name__ == "__main__":
    unittest.main()
