"""Tests for the art apply sweep: child command line, the shared loop, and a real child."""

from __future__ import annotations

import json
import os
import sys
import unittest
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import tas_fixtures as fx  # noqa: E402 - beside this module
import ak_exit  # noqa: E402 - on sys.path through tas_located
import ak_sweep_child  # noqa: E402 - on sys.path through tas_located
import tas_apply  # noqa: E402 - import follows the src sys.path bootstrap
import tas_child  # noqa: E402 - import follows the src sys.path bootstrap
import tas_ledger  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan_fixes  # noqa: E402 - on sys.path through tas_located
import ts_sweep_ledger  # noqa: E402 - on sys.path through tas_located
import ts_sweep_run  # noqa: E402 - on sys.path through tas_located
from ta_rules import ArtRules  # noqa: E402 - on sys.path through tas_located

_NOW = datetime(2026, 12, 14, tzinfo=UTC)
_PICTURE_FLAGS = ("--cover", "--square", "--shrink", "--crop")


def _no_tool(_argv: object, _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("no jpegtran is needed for a PNG cover")


class ChildArgvTest(unittest.TestCase):
    def test_the_command_line_is_apply_with_named_options_only(self) -> None:
        album = Path("/lib/A/B")
        argv = tas_child.build_art_argv(album, python="py")
        self.assertEqual(argv[0], "py")
        self.assertEqual(Path(argv[1]), tas_child.ART_SCRIPT)
        self.assertEqual(argv[2:], ["--album", str(album), "--mode", "apply"])

    def test_rules_dry_run_and_changed_list_are_passed_through(self) -> None:
        album = Path("/lib/A/B")
        rules = Path("/r.toml")
        changed = Path("/c.txt")
        argv = tas_child.build_art_argv(
            album,
            rules=rules,
            dry_run=True,
            changed_list=changed,
        )
        self.assertEqual(
            argv[2:],
            [
                "--album",
                str(album),
                "--mode",
                "apply",
                "--rules",
                str(rules),
                "--dry-run",
                "--changed-list",
                str(changed),
            ],
        )

    def test_no_picture_changing_option_ever_appears(self) -> None:
        argv = tas_child.build_art_argv(
            Path("/lib/A/B"), rules=Path("/r"), dry_run=True, changed_list=Path("/c")
        )
        for flag in _PICTURE_FLAGS:
            self.assertNotIn(flag, argv)
        self.assertTrue(tas_child.ART_SCRIPT.is_file())


class ApplySweepCase(fx.LibraryCase):
    """A library of two dirty albums and one clean one, a rules file, and a fake child."""

    def setUp(self) -> None:
        """Build the library and the rules file (ruling P8: nothing reads the real one)."""
        super().setUp()
        fx.dirty_album(self.library, "Band", "A")
        fx.dirty_album(self.library, "Band", "B")
        fx.clean_album(self.library, "Band", "C")
        self.rules = self.root / "rules.toml"
        self.rules.write_text("[art]\nmin_px = 16\n", encoding="utf-8", newline="\n")
        self.argvs: list[list[str]] = []
        self.exit_code = ak_exit.EXIT_OK
        self.progress: list[str] = []
        self.which: Callable[[str], str | None] = lambda _name: None

    def child(
        self,
        argv: Sequence[str],
        _timeout: float,
        /,
        *,
        env: object = None,
    ) -> ak_sweep_child.ChildResult:
        """A fake child: record its command line and report the chosen exit code."""
        self.argvs.append(list(argv))
        return ak_sweep_child.ChildResult(exit_code=self.exit_code)

    def stripless_album(self) -> None:
        """An album whose only fix is a JPEG strip: metadata cover, matching sidecar."""
        folder = self.library / "Band" / "Exif"
        cover = fx.af.jpeg_bytes(fx.SMALL_PX, fx.SMALL_PX, exif=True)
        fx.af.write_mp3_with_pictures(
            folder / "01.mp3",
            [(3, "image/jpeg", cover, "")],
            frames={"TPE2": "Band", "TALB": "Exif"},
        )
        (folder / "folder.jpg").write_bytes(cover)

    def stripless_album_needing_a_sidecar(self) -> Path:
        """An album with a metadata JPEG cover and no sidecar: two fixes, one a strip."""
        folder = self.library / "Band" / "Exif"
        cover = fx.af.jpeg_bytes(fx.SMALL_PX, fx.SMALL_PX, exif=True)
        fx.af.write_mp3_with_pictures(
            folder / "01.mp3",
            [(3, "image/jpeg", cover, "")],
            frames={"TPE2": "Band", "TALB": "Exif"},
        )
        return folder

    def sweep(
        self, wiring_child: ak_sweep_child.ChildRunner | None = None, **options: object
    ) -> ts_sweep_run.ApplySweepReport:
        """Run the sweep over the library with the fake (or given) child."""
        wiring = ts_sweep_run.SweepWiring(
            run_child=wiring_child or self.child,
            sleep=lambda _s: None,
            now=lambda: _NOW,
            environ=self.env,
        )
        return tas_apply.run_apply_sweep(
            ts_sweep_run.ApplySweepOptions(
                library=self.library,
                rules_path=self.rules,
                **options,  # type: ignore[arg-type]
            ),
            wiring,
            self.progress.append,
            run=_no_tool,
            which=self.which,
        )


class ApplySweepTest(ApplySweepCase):
    def test_one_child_per_dirty_album_and_the_clean_one_is_passed_over(self) -> None:
        report = self.sweep()
        self.assertEqual([Path(a[3]).name for a in self.argvs], ["A", "B"])
        self.assertEqual((len(report.visited), report.skipped_clean), (2, 1))
        for argv in self.argvs:
            for flag in _PICTURE_FLAGS:
                self.assertNotIn(flag, argv)

    def test_a_second_run_skips_every_album_the_art_ledger_holds(self) -> None:
        self.sweep()
        self.argvs.clear()
        again = self.sweep()
        self.assertEqual((again.skipped_done, self.argvs), (3, []))
        self.assertTrue(tas_ledger.ledger_path(self.library, self.env).is_file())
        self.assertFalse(ts_sweep_ledger.ledger_path(self.library, self.env).exists())

    def test_changed_rules_void_the_ledger(self) -> None:
        self.sweep()
        self.rules.write_text("[art]\nmin_px = 17\n", encoding="utf-8", newline="\n")
        self.assertEqual(self.sweep().skipped_done, 0)

    def test_dry_run_records_nothing(self) -> None:
        self.sweep(dry_run=True)
        self.assertFalse(tas_ledger.ledger_path(self.library, self.env).exists())
        self.assertTrue(all("--dry-run" in a for a in self.argvs))

    def test_a_failed_child_is_an_error_and_the_sweep_goes_on(self) -> None:
        self.exit_code = ak_exit.EXIT_CANNOT_RUN
        report = self.sweep()
        self.assertEqual(len(report.visited), 2)
        self.assertTrue(report.has_errors)

    def test_an_unreadable_album_is_handed_to_a_child_to_record(self) -> None:
        (self.library / "Band" / "Empty").mkdir()
        self.sweep()
        self.assertIn("Empty", [Path(a[3]).name for a in self.argvs])

    def test_limit_applies_to_visited_albums(self) -> None:
        self.assertEqual(len(self.sweep(limit=1).visited), 1)

    def test_a_skipped_strip_is_warned_and_the_album_is_not_recorded_clean(
        self,
    ) -> None:
        self.stripless_album()
        report = self.sweep()
        self.assertEqual((report.skipped_held, report.skipped_clean), (1, 1))
        self.assertTrue(any("jpegtran" in line for line in self.progress))
        self.assertTrue(
            any("Band/Exif: not recorded clean" in x for x in self.progress)
        )
        self.assertIn(
            "held back 1", ts_sweep_run.format_apply_sweep_text(report, prog="p")
        )
        self.assertEqual(
            json.loads(ts_sweep_run.format_apply_sweep_json(report))["skipped_held"], 1
        )
        again = self.sweep()
        self.assertEqual((again.skipped_done, again.skipped_held), (3, 1))

    def test_a_skipped_strip_beside_another_fix_runs_but_is_not_recorded_done(
        self,
    ) -> None:
        self.stripless_album_needing_a_sidecar()
        report = self.sweep()
        held = [v for v in report.visited if v.album == "Band/Exif"]
        self.assertEqual([v.status for v in held], [ts_sweep_ledger.VisitStatus.HELD])
        self.assertFalse(report.has_errors)
        self.assertTrue(any("Band/Exif: not recorded done" in x for x in self.progress))
        self.argvs.clear()
        again = self.sweep()
        self.assertIn("Exif", [Path(a[3]).name for a in self.argvs])
        self.assertEqual(again.skipped_done, 3)

    def test_each_album_is_planned_once_per_visit(self) -> None:
        self.stripless_album_needing_a_sidecar()
        real = tas_apply.ta_plan.plan_apply
        with mock.patch.object(
            tas_apply.ta_plan, "plan_apply", side_effect=real
        ) as planned:
            self.sweep()
        albums = [c.args[0].art.album.name for c in planned.call_args_list]
        self.assertEqual(sorted(albums), ["A", "B", "C", "Exif"])

    def test_the_skip_note_carries_the_shared_words(self) -> None:
        notes: list[str] = []
        ta_plan_fixes.strip_or_keep(
            fx.af.jpeg_bytes(8, 8, exif=True), "x", notes, _no_tool, lambda _n: None
        )
        self.assertIn(tas_apply.STRIP_SKIPPED, notes[0])
        self.assertIs(tas_apply.STRIP_SKIPPED, ta_plan_fixes.STRIP_SKIPPED)

    def test_with_jpegtran_present_there_is_no_warning_and_no_hold(self) -> None:
        self.which = lambda _name: "/usr/bin/jpegtran"
        self.sweep()
        self.assertFalse(any("jpegtran" in line for line in self.progress))

    def test_needs_fix_judges_dirty_clean_and_unreadable_albums(self) -> None:
        rules = ArtRules(min_px=16)

        def needs(name: str) -> bool:
            return tas_apply.album_needs_fix(
                self.library / "Band" / name, rules, _no_tool, lambda _n: None
            )

        self.assertTrue(needs("A"))
        self.assertFalse(needs("C"))
        (self.library / "Band" / "Empty").mkdir()
        self.assertTrue(needs("Empty"))


class LiveChildTest(ApplySweepCase):
    """The boundary smoke test: the real `art.py` runs as a child process."""

    def test_a_real_child_fixes_the_dirty_albums_and_leaves_the_clean_one(self) -> None:
        env = {**self.env, "PATH": os.environ.get("PATH", "")}
        listed = self.root / "changed.txt"
        wiring = ts_sweep_run.SweepWiring(
            run_child=ak_sweep_child.run_child,
            sleep=lambda _s: None,
            now=lambda: _NOW,
            environ=env,
        )
        options = ts_sweep_run.ApplySweepOptions(
            library=self.library, rules_path=self.rules, changed_list=listed
        )
        report = tas_apply.run_apply_sweep(options, wiring, lambda _t: None)
        self.assertFalse(report.has_errors, report.visited)
        self.assertEqual([v.changed for v in report.visited], [1, 1])
        self.assertEqual(report.skipped_clean, 1)
        for name in ("A", "B"):
            album = self.library / "Band" / name
            self.assertTrue(
                (album / "folder.png").exists() or (album / "folder.jpg").exists()
            )
            self.assertTrue((album / ".tagsmith-art").is_dir())
        self.assertFalse((self.library / "Band" / "C" / ".tagsmith-art").exists())
        self.assertEqual(
            sorted(listed.read_text(encoding="utf-8").split()),
            [str(self.library / "Band" / n / "01.mp3") for n in ("A", "B")],
        )
        again = tas_apply.run_apply_sweep(options, wiring, lambda _t: None)
        self.assertEqual((again.skipped_done, again.visited), (3, ()))

    def test_the_report_formats_through_the_shared_formatters(self) -> None:
        report = self.sweep()
        text = ts_sweep_run.format_apply_sweep_text(report, prog="art-sweep")
        self.assertIn("Band/A", text)
        payload = json.loads(ts_sweep_run.format_apply_sweep_json(report))
        self.assertEqual(payload["mode"], "apply")


if __name__ == "__main__":
    unittest.main()
