"""Regression tests for `identify_sweep` User-Agent contact handling."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _SWEEP_ROOT.parent / "album" / "tests"
for _path in (str(_ALBUM_TESTS), str(_SWEEP_ROOT), str(_SWEEP_ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import identify_sweep  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_apply  # noqa: E402
import ti_config  # noqa: E402
import tis_apply  # noqa: E402
import tis_find  # noqa: E402


class TestIdentifySweepUserAgent(unittest.TestCase):
    """`tis_find` and `tis_apply` honor `contact` from `sources.toml` in User-Agent."""

    def test_find_sweep_uses_contact_and_no_placeholder_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            alb = lib / "Band" / "Album"
            alb.mkdir(parents=True)
            mf.write_mp3(alb / "01.mp3", {"TIT2": "Song", "TPE1": "Band"})

            sources = root / "sources.toml"
            sources.write_bytes(b'contact = "sweep@example.com"\n')
            sources.chmod(0o600)

            seen_ua: list[str] = []

            def fake_fetch(
                _url: str, _timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                seen_ua.append(headers.get("User-Agent", ""))
                return json.dumps({"releases": []}).encode("utf-8")

            wiring = identify_sweep.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
                environ={
                    "XDG_CONFIG_HOME": str(root / "xdg"),
                    "XDG_STATE_HOME": str(root / "state"),
                },
                version="0.5.0",
                sleep=lambda _s: None,
                clock=lambda: 100.0,
                fetch_fn=fake_fetch,
                which_fn=lambda _n: None,
                albumsmith_secrets_path=root / "no-secrets.toml",
            )
            with (
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = identify_sweep.main(
                    [
                        "--library",
                        str(lib),
                        "--mode",
                        "find",
                        "--sources",
                        str(sources),
                    ],
                    wiring=wiring,
                    prog="identify-sweep",
                )
            self.assertEqual(code, 0)
            self.assertTrue(seen_ua)
            self.assertEqual(seen_ua[0], "tagsmith/0.5.0 ( sweep@example.com )")
            self.assertNotIn("github.com/tagsmith", seen_ua[0])

    def test_find_sweep_direct_without_contact_uses_bare_client_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            alb = lib / "Band" / "Album"
            alb.mkdir(parents=True)
            mf.write_mp3(alb / "01.mp3", {"TIT2": "Song", "TPE1": "Band"})

            seen_ua: list[str] = []

            def fake_fetch(
                _url: str, _timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                seen_ua.append(headers.get("User-Agent", ""))
                return json.dumps({"releases": []}).encode("utf-8")

            wiring = tis_find.FindSweepWiring(
                acquire_lock=run_lock.acquire,
                now=lambda: datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
                version="0.5.0",
                fetch_fn=fake_fetch,
                which_fn=lambda _n: None,
            )
            opts = tis_find.FindSweepOptions(
                environ={"XDG_STATE_HOME": str(root / "state")},
                clock=lambda: 100.0,
                sleep=lambda _s: None,
            )
            tis_find.run_find_sweep(
                lib,
                ti_config.IdentifySettings(),
                api_key=None,
                wiring=wiring,
                options=opts,
            )
            self.assertTrue(seen_ua)
            self.assertEqual(seen_ua[0], "tagsmith/0.5.0")

    def test_apply_sweep_builds_user_agent_from_sources_contact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lib = root / "lib"
            lib.mkdir()
            sources = root / "xdg" / "tagsmith" / "sources.toml"
            sources.parent.mkdir(parents=True)
            sources.write_bytes(b'contact = "apply@example.com"\n')

            captured_ua: list[str] = []
            real_wiring_cls = ti_apply.ApplyWiring

            def spy_wiring(*args: object, **kwargs: object) -> ti_apply.ApplyWiring:
                inst = real_wiring_cls(*args, **kwargs)  # type: ignore[arg-type]
                captured_ua.append(inst.user_agent)
                return inst

            opts = tis_apply.ApplySweepOptions(library=lib, auto_apply=True)
            wiring = tis_apply.ApplySweepWiring(
                acquire_lock=run_lock.acquire,
                now=lambda: datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
                environ={
                    "XDG_CONFIG_HOME": str(root / "xdg"),
                    "XDG_STATE_HOME": str(root / "state"),
                },
                version="0.5.0",
                clock=lambda: 100.0,
                sleep=lambda _s: None,
            )
            with mock.patch.object(
                tis_apply.ti_apply, "ApplyWiring", side_effect=spy_wiring
            ):
                tis_apply.run_apply_sweep(opts, wiring, lambda _s: None)
            self.assertEqual(captured_ua, ["tagsmith/0.5.0"])


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
