"""CLI tests for `identify.py` and loader folding in `tests/test_*.py`."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_TOOL_ROOT = Path(__file__).resolve().parent
_ALBUM_TESTS = _TOOL_ROOT.parent / "album" / "tests"
for _path in (str(_TOOL_ROOT), str(_TOOL_ROOT / "tests"), str(_ALBUM_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import identify  # noqa: E402 - import follows the sys.path bootstrap above
import bounded_run  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_modes  # noqa: E402
import ti_proposal  # noqa: E402

_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_MBID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


_MB_RELEASE_JSON = (
    '{"id":"' + _MBID + '","title":"Demo Album","date":"2024-02-03","country":"US",'
    '"status":"Official","artist-credit":[{"name":"Demo Artist","artist":{"id":'
    '"cccccccc-cccc-cccc-cccc-cccccccccccc","name":"Demo Artist","sort-name":'
    '"Artist, Demo"}}],"release-group":{"id":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",'
    '"primary-type":"Album","secondary-types":[]},"genres":[{"name":"rock","count":3}],'
    '"media":[{"position":1,"format":"CD","tracks":[{"position":1,"id":'
    '"22222222-2222-2222-2222-222222222222","title":"Opening Track","length":180000,'
    '"recording":{"id":"11111111-1111-1111-1111-111111111111","title":"Opening Track",'
    '"length":180000},"artist-credit":[{"name":"Demo Artist","artist":{"id":'
    '"cccccccc-cccc-cccc-cccc-cccccccccccc","name":"Demo Artist","sort-name":'
    '"Artist, Demo"}}]}]}]}'
)


def _mb_release_payload() -> bytes:
    return _MB_RELEASE_JSON.encode("utf-8")


class IdentifyCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.album = self.root / "Demo Album"
        self.album.mkdir()
        self.xdg = self.root / "xdg"
        self.xdg.mkdir()
        self.t1 = mf.write_mp3(
            self.album / "01.mp3",
            {
                "TIT2": "Old Title",
                "TPE1": "Demo Artist",
                "TALB": "Demo Album",
                "TRCK": "1",
            },
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wiring(
        self,
        *,
        acquire_lock: object | None = None,
        fetch_fn: object | None = None,
        run_fn: object | None = None,
        which_fn: object | None = None,
    ) -> ti_modes.Wiring:
        return ti_modes.Wiring(
            acquire_lock=acquire_lock or run_lock.acquire,  # type: ignore[arg-type]
            now=lambda: _NOW,
            environ={
                "XDG_CONFIG_HOME": str(self.xdg),
                "XDG_STATE_HOME": str(self.root / "state"),
            },
            version="0.1.0",
            fetch_fn=fetch_fn,  # type: ignore[arg-type]
            run_fn=run_fn,  # type: ignore[arg-type]
            sleep_fn=lambda _s: None,
            which_fn=which_fn,  # type: ignore[arg-type]
            albumsmith_secrets_path=self.root / "no-secrets.toml",
        )

    def _run(
        self,
        *argv: str,
        acquire_lock: object | None = None,
        fetch_fn: object | None = None,
        run_fn: object | None = None,
        which_fn: object | None = None,
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = identify.main(
                ["--album", str(self.album), *argv],
                wiring=self._wiring(
                    acquire_lock=acquire_lock,
                    fetch_fn=fetch_fn,
                    run_fn=run_fn,
                    which_fn=which_fn,
                ),
                prog="tagsmith identify",
            )
        return code, out.getvalue(), err.getvalue()

    def test_scan_text_and_json(self) -> None:
        code, out, _err = self._run("--mode", "scan")
        self.assertEqual(code, 0)
        self.assertIn("01.mp3", out)
        code, out, _err = self._run("--mode", "scan", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["mode"], "scan")
        self.assertEqual(doc["track_count"], 1)
        self.assertFalse(doc["has_consistent_mbids"])

    def test_find_and_dismiss(self) -> None:
        def fake_fetch(_url: str, _timeout: float, _headers: object) -> bytes:
            return _mb_release_payload()

        code, out, _err = self._run(
            "--mode", "find", "--mbid", _MBID, "--json", fetch_fn=fake_fetch
        )
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["mode"], "find")
        self.assertEqual(doc["selected_index"], 0)
        self.assertEqual(doc["candidates"][0]["mbid"], _MBID)
        self.assertTrue(ti_proposal.proposal_dir(self.album).is_dir())

        locks: list[Path] = []

        def track_lock(path: Path) -> object:
            locks.append(path)
            return run_lock.acquire(path)

        code, out, _err = self._run(
            "--mode", "find", "--dismiss", "--json", acquire_lock=track_lock
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["dismissed"])
        self.assertEqual(len(locks), 1)
        self.assertFalse(ti_proposal.proposal_dir(self.album).exists())

        code, out, _err = self._run(
            "--mode", "find", "--dismiss", acquire_lock=track_lock
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(locks), 1)
        self.assertIn("no pending proposal", out.lower())

    def test_find_without_mbid_forwards_acoustid_and_degrades(self) -> None:
        import subprocess

        mb_search = json.dumps({"releases": [{"id": _MBID}]}).encode("utf-8")
        mb_release = _mb_release_payload()
        aid_key = "aid-probe-0042"
        rec_id = "11111111-1111-1111-1111-111111111111"
        aid_body = json.dumps(
            {
                "status": "ok",
                "results": [
                    {"recordings": [{"id": rec_id, "releases": [{"id": _MBID}]}]}
                ],
            }
        ).encode("utf-8")
        (self.album / "ignored.flac").write_bytes(b"not-mp3")

        seen_deg: list[str] = []

        def deg_fetch(url: str, _t: float, _h: object) -> bytes:
            seen_deg.append(url)
            return mb_search if "/ws/2/release?" in url else mb_release

        code, out, _err = self._run("--mode", "find", "--json", fetch_fn=deg_fetch)
        doc = json.loads(out)
        self.assertEqual(
            (code, doc["degraded_reason"], doc["selected_index"]),
            (0, "no AcoustID API key configured", 0),
        )
        self.assertTrue(any("/ws/2/release?" in u for u in seen_deg))
        self.assertEqual(doc["candidates"][0]["mbid"], _MBID)
        self.assertIsNotNone(ti_proposal.load_proposal(self.album))

        sources = self.root / "sources.toml"
        sources.write_text(
            f'acoustid_api_key = "{aid_key}"\n', encoding="utf-8", newline="\n"
        )
        sources.chmod(0o600)
        seen_urls: list[str] = []
        fp_calls: list[str] = []

        def fake_run(argv: object, _t: float) -> subprocess.CompletedProcess[str]:
            cmd = list(argv)  # type: ignore[call-overload]
            fp_calls.append(str(cmd[-1]))
            return subprocess.CompletedProcess(
                cmd, 0, '{"duration": 180.0, "fingerprint": "AQAD"}', ""
            )

        def aid_fetch(url: str, _t: float, _h: object) -> bytes:
            seen_urls.append(url)
            return aid_body if "api.acoustid.org" in url else mb_release

        code, out, _err = self._run(
            "--mode",
            "find",
            "--sources",
            str(sources),
            "--json",
            fetch_fn=aid_fetch,
            run_fn=fake_run,
            which_fn=lambda n: "fpcalc" if n == "fpcalc" else None,
        )
        doc = json.loads(out)
        self.assertEqual((code, doc["degraded_reason"]), (0, None))
        self.assertEqual(len(fp_calls), 1)
        self.assertTrue(fp_calls[0].endswith("01.mp3"))
        self.assertTrue(
            any(
                "api.acoustid.org" in u
                and f"client={aid_key}" in u
                and "meta=recordings+releaseids" in u
                for u in seen_urls
            )
        )

    def test_apply_dry_run_apply_undo_progress_changed_list_prune_accept(self) -> None:
        def fake_fetch(_url: str, _timeout: float, _headers: object) -> bytes:
            return _mb_release_payload()

        before = self.t1.read_bytes()
        code, out, _err = self._run(
            "--mode", "find", "--mbid", _MBID, fetch_fn=fake_fetch
        )
        self.assertEqual(code, 0)
        self.assertIn("Opening Track", out)

        code, out, _err = self._run("--mode", "apply", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["dry_run"])
        self.assertEqual(self.t1.read_bytes(), before)

        changed_file = self.root / "changed.txt"
        code, out, _err = self._run(
            "--mode",
            "apply",
            "--candidate",
            "0",
            "--changed-list",
            str(changed_file),
            "--progress-lines",
        )
        self.assertEqual(code, 0)
        self.assertIn("backup: .tagsmith-identify/", out)
        self.assertIn("track 1 of 1", out)
        self.assertIn("undo identify 1", out)
        self.assertEqual(
            changed_file.read_text(encoding="utf-8").strip(), str(self.t1.resolve())
        )
        self.assertNotEqual(self.t1.read_bytes(), before)

        undo_changed = self.root / "undo-changed.txt"
        code, out, _err = self._run(
            "--mode",
            "undo",
            "--pending",
            "--changed-list",
            str(undo_changed),
            "--progress-lines",
        )
        self.assertEqual(code, 0)
        self.assertIn("backup: .tagsmith-identify/", out)
        self.assertIn("undo tags 0", out)
        self.assertIn("undo art 0", out)
        self.assertEqual(self.t1.read_bytes(), before)

        code, out, _err = self._run("--mode", "prune", "--dry-run")
        self.assertEqual(code, 0)
        code, out, _err = self._run("--mode", "prune", "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "prune"))

        code, out, _err = self._run("--mode", "accept", "--dry-run")
        self.assertEqual(code, 0)
        code, out, _err = self._run("--mode", "accept", "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "accept"))
        self.assertFalse((self.album / ".tagsmith-identify").exists())

    def test_misplaced_and_conflicting_flags_exit_2(self) -> None:
        cases = (
            ("--mode", "scan", "--candidate", "0"),
            ("--mode", "scan", "--mbid", _MBID),
            ("--mode", "apply", "--dismiss"),
            ("--mode", "scan", "--sources", "s.toml"),
            ("--mode", "undo", "--rules", "r.toml"),
            ("--mode", "scan", "--dry-run"),
            ("--mode", "apply", "--run-id", "x"),
            ("--mode", "apply", "--pending"),
            ("--mode", "undo", "--pending", "--run-id", "x"),
            ("--mode", "apply", "--dry-run", "--changed-list", "c.txt"),
            ("--mode", "apply", "--progress-lines", "--json"),
            ("--mode", "apply", "--candidate", "0", "--mbid", _MBID),
            ("--mode", "find", "--dismiss", "--mbid", _MBID),
        )
        for argv in cases:
            with (
                self.subTest(argv=argv),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as caught,
            ):
                self._run(*argv)
            self.assertEqual(caught.exception.code, 2)

    def test_interrupt_and_lost_report_exit_codes(self) -> None:
        with mock.patch.object(ti_modes, "dispatch", side_effect=KeyboardInterrupt):
            code, _out, err = self._run("--mode", "scan")
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err)

        class Gone(io.StringIO):
            def write(self, _text: str) -> int:
                raise OSError("closed")

        with (
            mock.patch.object(sys, "stdout", Gone()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = identify.main(
                ["--album", str(self.album), "--mode", "scan"],
                wiring=self._wiring(),
            )
        self.assertEqual(code, 3)

    def test_subprocess_scan_and_help(self) -> None:
        done = bounded_run.run_bounded(
            [
                sys.executable,
                str(_TOOL_ROOT / "identify.py"),
                "--album",
                str(self.album),
                "--mode",
                "scan",
                "--json",
            ],
            timeout=60.0,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["mode"], "scan")

        help_text = identify.build_parser("identify").format_help()
        self.assertIn("(default: scan)", help_text)
        self.assertNotIn("(default: None)", help_text)

    def test_error_reports_and_real_wiring(self) -> None:
        import importlib

        import ti_located
        import ti_report
        from ts_records import OutcomeStatus, TrackOutcome

        # Exercise ti_located reload branch when album/src is already on sys.path.
        importlib.reload(ti_located)
        # real_wiring reads pyproject.toml version cleanly.
        wired = ti_modes.real_wiring()
        self.assertTrue(wired.version)

        # Missing proposal exits 2 through main()'s TagsmithError handler.
        code, _out, err = self._run("--mode", "apply")
        self.assertEqual(code, 2)
        self.assertIn("no proposal", err)

        # Client failure during find wraps into TagsmithError (exit 2).
        def fail_fetch(_url: str, _timeout: float, _headers: object) -> bytes:
            raise OSError("offline")

        code, _out, err = self._run(
            "--mode", "find", "--mbid", _MBID, fetch_fn=fail_fetch
        )
        self.assertEqual(code, 2)
        self.assertIn("identify failed", err)

        # Track count mismatch during apply exits 2 and prints refusal.
        payload = json.loads(_mb_release_payload())
        payload["media"][0]["tracks"].append(
            {
                "position": 2,
                "id": "55555555-5555-5555-5555-555555555555",
                "title": "Extra",
                "length": 100000,
                "recording": {
                    "id": "66666666-6666-6666-6666-666666666666",
                    "title": "Extra",
                },
                "artist-credit": payload["media"][0]["tracks"][0]["artist-credit"],
            }
        )
        raw_two = json.dumps(payload).encode("utf-8")
        code, out, err = self._run(
            "--mode", "apply", "--mbid", _MBID, fetch_fn=lambda _u, _t, _h: raw_two
        )
        self.assertEqual(code, 2)
        self.assertIn("refused", err)
        self.assertIn("track count mismatch", out)

        # Refused accept (unknown entry inside .tagsmith-identify/) exits 2.
        bad_parent = self.album / ".tagsmith-identify"
        bad_parent.mkdir(exist_ok=True)
        (bad_parent / "stray.txt").write_text("x", encoding="utf-8", newline="\n")
        code, out, _err = self._run("--mode", "accept")
        self.assertEqual(code, 2)
        self.assertIn("refused", out)

        # Empty/degraded/auto-pick find formatting and apply/undo report branches.
        empty_prop = ti_proposal.IdentifyProposal(
            degraded_reason="no key", auto_pick_mbid=_MBID
        )
        rendered_find = ti_report.format_find(self.album, empty_prop, json_out=False)
        self.assertIn("degraded: no key", rendered_find)
        self.assertIn(f"auto-pick: {_MBID}", rendered_find)
        self.assertIn("no matching releases", rendered_find)

        import ik_models
        import ti_apply
        from ts_undo import UndoReport

        rel = ik_models.ReleaseCandidate(mbid=_MBID, title="T", artist="A")
        no_diff_prop = ti_proposal.IdentifyProposal(candidates=(rel,), diffs=())
        self.assertIn(
            _MBID, ti_report.format_find(self.album, no_diff_prop, json_out=False)
        )
        rep = ti_apply.IdentifyApplyReport(
            album=self.album,
            run_id="r1",
            dry_run=False,
            release=rel,
            outcomes=(
                ("a.mp3", TrackOutcome(OutcomeStatus.UNCHANGED)),
                ("b.mp3", TrackOutcome(OutcomeStatus.ERROR, error="bad")),
            ),
            not_reached=("c.mp3",),
            record_error="recfail",
            proposal_cleared=True,
        )
        rendered_apply = ti_report.format_apply(rep, json_out=False)
        self.assertIn("record error: recfail", rendered_apply)
        self.assertIn("cleared", rendered_apply)
        self.assertIn("c.mp3", rendered_apply)

        undo_json = ti_report.format_undo(
            UndoReport("r1", True, ()), album=self.album, json_out=True
        )
        self.assertEqual(json.loads(undo_json)["mode"], "undo")


def load_tests(
    loader: unittest.TestLoader, standard: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold every `tests/test_*.py` module into this suite for `check_all`."""
    suite_dir = _TOOL_ROOT / "tests"
    standard.addTests(
        loader.discover(
            str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
        )
    )
    return standard


if __name__ == "__main__":
    unittest.main()
