"""Tripwire: the art half's unit tests, and `scan` and `apply`, open no connection."""

from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(_TESTS.parent), str(_TESTS.parent / "src"), str(_TESTS)]

import art_cli_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - beside this module
import bounded_run  # noqa: E402 - on sys.path through the art bootstrap

_CHILD = """
import socket, sys, unittest
def refuse(*_a, **_k):
    raise AssertionError("a unit test tried to reach the network")
socket.socket.connect = refuse
socket.create_connection = refuse
suite = unittest.defaultTestLoader.discover(sys.argv[1], pattern="test_ta_*.py", top_level_dir=sys.argv[1])
result = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
"""
_TIMEOUT_S = 900.0


def _refuse(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("scan or apply tried to reach the network")


class OfflineTripwireTest(unittest.TestCase):
    def test_unit_suites_pass_with_the_network_refused(self) -> None:
        done = bounded_run.run_bounded(
            [sys.executable, "-c", _CHILD, str(_TESTS)], timeout=_TIMEOUT_S
        )
        self.assertEqual(done.returncode, 0, done.stderr[-4000:])


class OfflineModesTest(art_cli_case.CliCase):
    """Ruling P9: `scan` and `apply` end to end, in-process, sockets blocked."""

    def test_scan_and_apply_never_connect(self) -> None:
        guard = af.FakeFetch({})
        with (
            mock.patch.object(socket.socket, "connect", _refuse),
            mock.patch.object(socket, "create_connection", _refuse),
        ):
            self.assertEqual(self.run_art("--mode", "scan", fetch=guard)[0], 0)
            self.assertEqual(self.run_art("--mode", "apply", fetch=guard)[0], 0)
        self.assertEqual(guard.calls, [])


if __name__ == "__main__":  # pragma: no cover - test suite entry point
    unittest.main()
