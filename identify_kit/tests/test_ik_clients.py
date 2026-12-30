"""Tests for `ik_clients`: MBID parsing, pacing, fpcalc, and AcoustID lookup."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from collections.abc import Mapping, Sequence
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "deterministic",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("deterministic")

_KIT_ROOT = Path(__file__).resolve().parents[1]
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

ik_clients = identify_kit.ik_clients

_VALID_UUID = "12345678-1234-5678-9abc-def012345678"
_VALID_UUID_UPPER = "12345678-1234-5678-9ABC-DEF012345678"
_REL_UUID_1 = "11111111-1111-1111-1111-111111111111"
_REL_UUID_2 = "22222222-2222-2222-2222-222222222222"
_REC_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_DEMO_CLIENT = "demo-acoustid-client"


def _const_fetch(body: bytes) -> ik_clients.FetchFn:
    def _fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
        return body

    return _fetch


class ParseMbidTest(unittest.TestCase):
    """Tests for `parse_mbid` including Hypothesis fuzzing."""

    def test_accepts_canonical_uuid_and_urls(self) -> None:
        self.assertEqual(ik_clients.parse_mbid(_VALID_UUID), _VALID_UUID)
        self.assertEqual(ik_clients.parse_mbid(f"  {_VALID_UUID_UPPER}\n"), _VALID_UUID)
        for url in (
            f"https://musicbrainz.org/release/{_VALID_UUID}",
            f"https://www.musicbrainz.org/release/{_VALID_UUID_UPPER}/",
            f"https://musicbrainz.org/release/{_VALID_UUID}/cover-art?x=1#top",
        ):
            with self.subTest(url=url):
                self.assertEqual(ik_clients.parse_mbid(url), _VALID_UUID)

    def test_rejects_invalid_inputs(self) -> None:
        bad_inputs = (
            "",
            "   ",
            "caf\u00e9",
            "not-a-uuid",
            "12345678-1234-5678-9abc-def01234567g",
            f"{_VALID_UUID}-extra",
            f"http://musicbrainz.org/release/{_VALID_UUID}",
            f"https://example.com/release/{_VALID_UUID}",
            f"https://musicbrainz.org/artist/{_VALID_UUID}",
            "https://musicbrainz.org/release/not-a-uuid",
            f"https://musicbrainz.org/release/{_VALID_UUID}\x00",
        )
        for bad in bad_inputs:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ik_clients.parse_mbid(bad)

    @given(st.text())
    def test_fuzz_parse_mbid(self, raw: str) -> None:
        """Property test for `# fuzz-target` `parse_mbid`."""
        try:
            parsed = ik_clients.parse_mbid(raw)
        except ValueError:
            return
        self.assertEqual(len(parsed), 36)
        self.assertEqual(parsed, parsed.lower())
        self.assertEqual(ik_clients.parse_mbid(parsed), parsed)


class PacerTest(unittest.TestCase):
    """Tests for `MusicBrainzPacer`."""

    def test_pacer_enforces_min_interval_across_calls(self) -> None:
        sleeps: list[float] = []
        times = iter([10.0, 10.0, 10.35, 11.0, 12.5, 12.5])
        pacer = ik_clients.MusicBrainzPacer(
            min_interval=1.0,
            clock_fn=lambda: next(times),
            sleep_fn=sleeps.append,
        )
        pacer.wait()
        pacer.wait()
        pacer.wait()
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 0.65)

    def test_pacer_rejects_negative_interval(self) -> None:
        with self.assertRaises(ValueError):
            ik_clients.MusicBrainzPacer(min_interval=-0.1)


class RunFpcalcTest(unittest.TestCase):
    """Tests for `run_fpcalc`."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.audio = Path(scratch.name) / "01.mp3"
        self.audio.write_bytes(b"")

    def test_parses_valid_json_output(self) -> None:
        def fake_run(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            self.assertEqual(argv[0], "fpcalc")
            self.assertEqual(timeout, ik_clients.FPCALC_TIMEOUT_SECONDS)
            return subprocess.CompletedProcess(
                list(argv),
                0,
                json.dumps({"duration": 215.4, "fingerprint": "AQAA_FP"}),
                "",
            )

        fp = ik_clients.run_fpcalc(self.audio, run_fn=fake_run)
        self.assertEqual(
            fp, ik_clients.Fingerprint(duration_seconds=215.4, fingerprint="AQAA_FP")
        )
        with self.assertRaisesRegex(ik_clients.IdentifyClientError, "finite"):
            ik_clients.lookup_acoustid(
                ik_clients.Fingerprint(duration_seconds=float("nan"), fingerprint="x"),
                "key",
                fetch_fn=lambda *_args: b"{}",
            )

    def test_raises_client_error_on_missing_timeout_oserror_nonzero(self) -> None:
        def fnf(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("fpcalc")

        def timeout_run(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(list(argv), timeout)

        def os_err(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            raise PermissionError("denied")

        def bad_exit(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(list(argv), 2, "", "decode failed")

        with self.assertRaises(ik_clients.IdentifyClientError) as ctx:
            ik_clients.run_fpcalc(self.audio, run_fn=fnf)
        self.assertIsInstance(ctx.exception.__cause__, FileNotFoundError)

        with self.assertRaisesRegex(ik_clients.IdentifyClientError, "timed out"):
            ik_clients.run_fpcalc(self.audio, run_fn=timeout_run)
        with self.assertRaisesRegex(ik_clients.IdentifyClientError, "failed"):
            ik_clients.run_fpcalc(self.audio, run_fn=os_err)
        with self.assertRaisesRegex(ik_clients.IdentifyClientError, "exited 2"):
            ik_clients.run_fpcalc(self.audio, run_fn=bad_exit)

    def test_raises_client_error_on_malformed_payload(self) -> None:
        for stdout in (
            "not json",
            "[]",
            json.dumps({"duration": True, "fingerprint": "abc"}),
            json.dumps({"duration": 0, "fingerprint": "abc"}),
            json.dumps({"duration": float("inf"), "fingerprint": "abc"}),
            json.dumps({"duration": 10**400, "fingerprint": "abc"}),
            json.dumps({"duration": 100.0, "fingerprint": ""}),
        ):
            with self.subTest(stdout=stdout):

                def bad_json(
                    argv: Sequence[str], timeout: float, body: str = stdout
                ) -> subprocess.CompletedProcess[str]:
                    return subprocess.CompletedProcess(list(argv), 0, body, "")

                with self.assertRaises(ik_clients.IdentifyClientError):
                    ik_clients.run_fpcalc(self.audio, run_fn=bad_json)


class LookupAcoustidTest(unittest.TestCase):
    """Tests for `lookup_acoustid`."""

    def test_lookup_acoustid_returns_recordings_and_release_ids(self) -> None:
        seen_urls: list[str] = []

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            seen_urls.append(url)
            self.assertEqual(timeout, ik_clients.HTTP_TIMEOUT_SECONDS)
            payload = {
                "status": "ok",
                "results": [
                    {
                        "id": "res-1",
                        "recordings": [
                            {
                                "id": _REC_UUID.upper(),
                                "releases": [
                                    {"id": _REL_UUID_1.upper()},
                                    {"id": _REL_UUID_1},
                                    {"id": _REL_UUID_2},
                                    {"id": "not-a-uuid"},
                                    {"id": 123},
                                    "bad-rel",
                                ],
                            },
                            {"id": "", "releases": "bad"},
                            "bad-rec",
                        ],
                    },
                    {"id": "res-2", "recordings": "bad"},
                    "bad-res",
                ],
            }
            return json.dumps(payload).encode("utf-8")

        fp = ik_clients.Fingerprint(duration_seconds=200.6, fingerprint="FP_DATA")
        match = ik_clients.lookup_acoustid(fp, _DEMO_CLIENT, fetch_fn=fake_fetch)
        self.assertIn("meta=recordings+releaseids", seen_urls[0])
        self.assertIn("duration=201", seen_urls[0])
        self.assertEqual(match.recording_ids, frozenset({_REC_UUID}))
        self.assertEqual(match.release_ids, (_REL_UUID_1, _REL_UUID_2))

    def test_error_does_not_leak_api_key_and_rejects_bad_bodies(self) -> None:
        marker = "redacted-client-token-value"

        def fail_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            raise urllib.error.URLError(f"boom {url}")

        fp = ik_clients.Fingerprint(duration_seconds=120.0, fingerprint="FP")
        with self.assertRaises(ik_clients.IdentifyClientError) as ctx:
            ik_clients.lookup_acoustid(fp, marker, fetch_fn=fail_fetch)
        self.assertNotIn(marker, str(ctx.exception))

        for body in (b"not-json", b"[]", b'{"status": "error"}'):
            with (
                self.subTest(body=body),
                self.assertRaises(ik_clients.IdentifyClientError),
            ):
                ik_clients.lookup_acoustid(
                    fp, _DEMO_CLIENT, fetch_fn=_const_fetch(body)
                )

        empty = ik_clients.lookup_acoustid(
            fp, _DEMO_CLIENT, fetch_fn=_const_fetch(b'{"status": "ok"}')
        )
        self.assertEqual(empty, ik_clients.AcoustIdMatch(frozenset(), ()))


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
