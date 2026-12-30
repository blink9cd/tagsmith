"""Every sweep mode names the links it skips, and touches nothing through them."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_SWEEP_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SWEEP_SRC not in sys.path:
    sys.path.insert(0, _SWEEP_SRC)

import ts_sweep_accept  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_run  # noqa: E402 - follows sys.path bootstrap
import ts_sweep_scan  # noqa: E402 - follows sys.path bootstrap
import ak_sweep_child  # noqa: E402 - on sys.path through ts_sweep_accept
import run_lock  # noqa: E402 - on sys.path through ts_sweep_accept
import ts_rules  # noqa: E402 - on sys.path through ts_sweep_accept

_NOW = datetime(2026, 12, 21, tzinfo=UTC)


class LinkNoticesTest(unittest.TestCase):
    """A library with one linked artist, and one linked artist that cannot be listed."""

    def setUp(self) -> None:
        """Build the library; its real artist is empty, so no mode has an album to run."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.library = self.root / "library"
        (self.library / "Band").mkdir(parents=True)
        self.run_folder = self.root / "outside" / "Album" / ".tagsmith"
        self.run_folder.mkdir(parents=True)
        locked = self.root / "locked"
        locked.mkdir()
        try:
            os.symlink(self.root / "outside", self.library / "Linked", True)
            os.symlink(locked, self.library / "Shut", True)
        except OSError:  # pragma: no cover - symlink privilege absent on Windows
            self.skipTest("symlinks not supported in this environment")
        real_iterdir = Path.iterdir

        def refuse(path: Path) -> Iterator[Path]:
            if path.name == "Shut":
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        self.enterContext(mock.patch.object(Path, "iterdir", refuse))
        self.rules_path = self.root / "rules.toml"
        self.rules_path.write_bytes(b"schema = 1\n")
        self.env = {
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }
        self.notices: list[str] = []

    def _assert_both_named(self) -> None:
        """One notice for the linked album and one for the artist nobody can list."""
        self.assertEqual(
            sorted(notice.split(":")[0] for notice in self.notices),
            ["skipped album Linked/Album", "skipped artist Shut"],
        )

    def test_accept_names_them_and_leaves_the_linked_run_folder(self) -> None:
        tally = ts_sweep_accept.run_accept_sweep(
            self.library,
            dry_run=False,
            wiring=ts_sweep_accept.AcceptWiring(
                acquire_lock=run_lock.acquire, now=lambda: _NOW, environ=self.env
            ),
            prog="sweep.py",
            emit=None,
            notice=self.notices.append,
        )
        self._assert_both_named()
        self.assertEqual((tally.albums, tally.skipped, tally.cleared), (1, 1, 0))
        self.assertTrue(self.run_folder.is_dir())

    def test_scan_names_them_and_counts_the_artist_as_an_error(self) -> None:
        report = ts_sweep_scan.scan_library(
            self.library,
            ts_rules.load_rules(self.rules_path, self.env),
            notice=self.notices.append,
        )
        self._assert_both_named()
        self.assertEqual(report.errors, ("skipped artist Shut: cannot list folder",))

    def test_apply_names_them(self) -> None:
        def _no_child(*_args: object, **_kwargs: object) -> ak_sweep_child.ChildResult:
            raise AssertionError(
                "no album should be run"
            )  # pragma: no cover - unreached

        report = ts_sweep_run.run_apply_sweep(
            ts_sweep_run.ApplySweepOptions(
                library=self.library, rules_path=self.rules_path
            ),
            ts_sweep_run.SweepWiring(
                run_child=_no_child,
                sleep=lambda _s: None,
                now=lambda: _NOW,
                environ=self.env,
            ),
            self.notices.append,
        )
        self._assert_both_named()
        self.assertEqual((report.skipped_linked, report.visited), (1, ()))


if __name__ == "__main__":
    unittest.main()
