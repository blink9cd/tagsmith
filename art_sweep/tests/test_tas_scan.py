"""Tests for the read-only library art scan and its reports."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_BAD_ART_BUILDER = _HERE.parents[1] / "art" / "samples" / "build_bad_art_album.py"
sys.path[:0] = [
    str(_HERE.parent / "src"),
    str(_HERE),
]

import tas_fixtures as fx  # noqa: E402 - beside this module
import tas_report  # noqa: E402 - import follows the src sys.path bootstrap
import tas_scan  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - on sys.path through tas_located


def _build_bad_art_album(dest: Path) -> None:
    """Invoke `art/samples/build_bad_art_album.py`'s `build_album` on *dest*."""
    spec = importlib.util.spec_from_file_location("_bad_art_builder", _BAD_ART_BUILDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        module.build_album(dest)
    finally:
        sys.modules.pop(spec.name, None)


_RULES = ArtRules(min_px=16)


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


class ScanLibraryTest(fx.LibraryCase):
    def setUp(self) -> None:
        """A library of the bad-art sample album plus one clean album."""
        super().setUp()
        _build_bad_art_album(self.library / "Example Band" / "Bad Art Album")
        fx.clean_album(self.library, "Zed", "Fine")

    def test_counts_each_check_with_example_albums(self) -> None:
        scan = tas_scan.scan_library(self.library, _RULES)
        counts = {c.check: c.albums for c in scan.checks}
        self.assertEqual(
            counts,
            {
                "not_square": 1,
                "has_metadata": 1,
                "several_images": 1,
                "tracks_differ": 1,
                "sidecar_missing": 1,
            },
        )
        examples = {c.check: c.examples for c in scan.checks}
        self.assertEqual(examples["not_square"], ("Example Band/Bad Art Album",))
        self.assertEqual((scan.albums_scanned, scan.albums_skipped), (2, 0))
        self.assertEqual(scan.find_albums, ())

    def test_examples_stop_at_three_while_counts_go_on(self) -> None:
        for name in ("D", "E", "F", "G"):
            fx.dirty_album(self.library, "Band", name)
        scan = tas_scan.scan_library(self.library, _RULES)
        missing = next(c for c in scan.checks if c.check == "sidecar_missing")
        self.assertEqual(missing.albums, 5)
        self.assertEqual(len(missing.examples), tas_scan.MAX_EXAMPLES)

    def test_albums_find_would_search_are_listed(self) -> None:
        fx.bare_album(self.library, "Band", "Bare")
        scan = tas_scan.scan_library(self.library, _RULES)
        self.assertEqual(scan.find_albums, ("Band/Bare",))

    def test_changes_no_byte_and_makes_no_folder(self) -> None:
        before = fx.snapshot(self.library)
        tas_scan.scan_library(self.library, _RULES)
        self.assertEqual(fx.snapshot(self.library), before)
        self.assertEqual(list(self.library.rglob(".tagsmith*")), [])

    def test_an_unreadable_album_and_a_link_are_reported_and_the_scan_goes_on(
        self,
    ) -> None:
        (self.library / "Band" / "Empty").mkdir(parents=True)
        outside = self.root / "Elsewhere"
        fx.bare_album(outside, "Band", "Z")
        _symlink_or_skip(self, self.library / "Linked", outside / "Band")
        notices: list[str] = []
        scan = tas_scan.scan_library(self.library, _RULES, notice=notices.append)
        self.assertEqual(len(scan.errors), 1)
        self.assertTrue(scan.errors[0].startswith("Band/Empty: "))
        self.assertEqual(scan.albums_skipped, 1)
        self.assertEqual(scan.albums_scanned, 2)
        self.assertTrue(any("link" in n for n in notices))


class UnlistableArtistTest(fx.LibraryCase):
    def test_an_artist_folder_that_cannot_be_listed_is_an_error_line(self) -> None:
        fx.bare_album(self.library, "Band", "A")
        locked = self.library / "Locked"
        locked.mkdir()
        real_iterdir = Path.iterdir

        def refuse(path: Path) -> Iterator[Path]:
            if path == locked:
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        notices: list[str] = []
        with mock.patch.object(Path, "iterdir", refuse):
            scan = tas_scan.scan_library(self.library, _RULES, notice=notices.append)
        self.assertEqual(scan.errors, ("skipped artist Locked: cannot list folder",))
        self.assertEqual(notices, list(scan.errors))
        self.assertEqual(scan.albums_scanned, 1)


class ReportTest(fx.LibraryCase):
    def setUp(self) -> None:
        """A library with one dirty and one clean album."""
        super().setUp()
        fx.dirty_album(self.library, "Band", "Dirty")
        fx.clean_album(self.library, "Band", "Fine")
        (self.library / "Band" / "Empty").mkdir()
        self.scan = tas_scan.scan_library(self.library, _RULES)

    def test_text_lists_each_check_and_the_errors(self) -> None:
        text = tas_report.format_scan_text(self.scan, prog="art-sweep")
        self.assertIn("sidecar_missing", text)
        self.assertIn("Band/Dirty", text)
        self.assertIn("Band/Empty", text)
        self.assertNotIn("Band/Fine", text)

    def test_text_of_a_clean_library_says_no_findings(self) -> None:
        tidy = self.root / "Tidy"
        fx.clean_album(tidy, "Band", "Fine")
        text = tas_report.format_scan_text(
            tas_scan.scan_library(tidy, _RULES), prog="art-sweep"
        )
        self.assertIn("no findings", text)

    def test_json_is_parseable_with_every_example_and_find_album(self) -> None:
        fx.bare_album(self.library, "Band", "Bare")
        scan = tas_scan.scan_library(self.library, _RULES)
        payload = json.loads(tas_report.format_scan_json(scan))
        self.assertEqual(payload["mode"], "scan")
        self.assertEqual(payload["find_albums"], ["Band/Bare"])
        self.assertEqual(payload["albums_scanned"], 3)
        self.assertIn("sidecar_missing", [c["check"] for c in payload["checks"]])


if __name__ == "__main__":
    unittest.main()
