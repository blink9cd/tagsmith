"""Entry 1B through the `album` CLI: consistency findings, notices, renames, and undo.

Covers `ts_run` (whole-album inspection, manifest recording of renames), `ts_report`
(text and `--json` consistency output), and `ts_modes` (`--track` resolution and
`--changed-list` final paths). Each album is synthetic and lives in a temporary folder.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ALBUM_DIR = _HERE.parent
sys.path[:0] = [str(_ALBUM_DIR), str(_ALBUM_DIR / "src"), str(_HERE)]

import album as album_cli  # noqa: E402 - import follows path bootstrap
import ak_exit  # noqa: E402 - import follows path bootstrap
import mp3_fixtures as fx  # noqa: E402 - import follows path bootstrap
import run_lock  # noqa: E402 - import follows path bootstrap
import ts_errors as te  # noqa: E402 - import follows path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows path bootstrap
import ts_layout as tl  # noqa: E402 - import follows path bootstrap
import ts_manifest as tm  # noqa: E402 - import follows path bootstrap
import ts_modes as tmod  # noqa: E402 - import follows path bootstrap
import ts_records as tr  # noqa: E402 - import follows path bootstrap
import ts_report as trep  # noqa: E402 - import follows path bootstrap
import ts_run as trun  # noqa: E402 - import follows path bootstrap
import ts_undo as tu  # noqa: E402 - import follows path bootstrap

#: Fixed UTC timestamp for deterministic run IDs.
_NOW = datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)
#: Rules that fix every deterministic check and opt in to renames.
_RENAME_RULES = """
schema = 1

[consistency]
rename_tracks = true
"""
#: Rules that fix track numbers but never rename.
_NO_RENAME_RULES = """
schema = 1

[consistency]
filenames = "report"
"""
#: Where the first track's opt-in rename puts it.
_RENAMED_ONE = "01 - Placeholder Artist - First Song.mp3"


def _album(root: Path) -> Path:
    """Write a two-track album whose names, numbers, and spacing need fixing."""
    album = root / "Placeholder Artist" / "Placeholder Album"
    common = {"TPE2": "Placeholder Artist", "TALB": "Other Album", "TDRC": "2024"}
    fx.write_mp3(
        album / "1.mp3",
        {**common, "TIT2": "First Song", "TPE1": "Placeholder Artist", "TRCK": "1"},
    )
    fx.write_mp3(
        album / "2.mp3",
        {**common, "TIT2": "Second  Song", "TPE1": "Placeholder Artist", "TRCK": "2"},
    )
    return album


def _rules_file(root: Path, text: str) -> Path:
    """Write *text* as a rules file under *root* and return its path."""
    path = root / "rules.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _wiring(root: Path) -> tmod.Wiring:
    """Real locks and a fixed clock, with state kept under *root*."""
    return tmod.Wiring(
        acquire_lock=run_lock.acquire,
        now=lambda: _NOW,
        environ={"XDG_STATE_HOME": str(root / "state")},
    )


def _cli(argv: list[str], root: Path) -> tuple[int, str, str]:
    """Run the album CLI with *argv*, returning (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = album_cli.main(argv, wiring=_wiring(root))
    return code, out.getvalue(), err.getvalue()


def _snapshot(album: Path) -> dict[str, bytes]:
    """Return {name: bytes} for every MP3 directly inside *album*."""
    return {path.name: path.read_bytes() for path in sorted(album.glob("*.mp3"))}


class ScanConsistencyTest(unittest.TestCase):
    """`--mode scan` reports consistency findings, folder notices, and renames."""

    def test_scan_text_and_json_show_findings_notices_and_rename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            rules = _rules_file(root, _RENAME_RULES)
            base = ["--album", str(album), "--mode", "scan", "--rules", str(rules)]

            code, text, _ = _cli(base, root)
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn("Consistency findings:", text)
            self.assertIn("track_numbers [fix]", text)
            self.assertIn("Album notices:", text)
            self.assertIn(
                'filenames: album folder "Placeholder Album" differs from TALB;'
                ' expected "Other Album"\n',
                text,
            )
            self.assertIn(f"rename to {_RENAMED_ONE}", text)

            code, out, _ = _cli([*base, "--json"], root)
            self.assertEqual(code, ak_exit.EXIT_OK)
            data = json.loads(out)
            self.assertTrue(
                any("album folder" in line for line in data["notices"]), data
            )
            first = data["tracks"][0]
            self.assertEqual(first["rename_to"], _RENAMED_ONE)
            numbers = [
                f
                for f in first["consistency_findings"]
                if f["check"] == "track_numbers"
            ]
            self.assertEqual(numbers[0]["after"], "01/02")
            self.assertEqual(numbers[0]["action"], "fix")
            self.assertFalse((album / tl.RUN_FOLDER_NAME).exists())

    def test_scan_one_track_still_judges_the_whole_album(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            rules = fx.rules(_NO_RENAME_RULES)
            report = trun.scan_album(album, rules, track=album / "1.mp3")
            self.assertEqual(len(report.plans), 1)
            plan = report.plans[0]
            assert plan.consistency is not None
            afters = {f.frame_key: f.after for f in plan.consistency.album_findings}
            self.assertEqual(afters["TRCK"], "01/02")

    def test_entry_1a_rules_report_findings_without_dirtying(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            rules = _rules_file(root, "schema = 1\n")
            code, out, _ = _cli(
                [
                    "--album",
                    str(album),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules),
                    "--json",
                ],
                root,
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            data = json.loads(out)
            self.assertEqual(data["dirty_tracks"], 0)
            actions = {
                f["action"] for t in data["tracks"] for f in t["consistency_findings"]
            }
            self.assertEqual(actions, {"report"})
            self.assertIsNone(data["tracks"][0]["rename_to"])


class ApplyConsistencyTest(unittest.TestCase):
    """`--mode apply` writes, renames, records, and lists final paths."""

    def test_apply_renames_records_and_lists_final_paths_then_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            before = _snapshot(album)
            rules = _rules_file(root, _RENAME_RULES)
            changed = root / "changed.txt"
            base = ["--album", str(album), "--rules", str(rules)]

            code, dry, _ = _cli([*base, "--mode", "apply", "--dry-run"], root)
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertIn(f"rename to {_RENAMED_ONE}", dry)
            self.assertEqual(_snapshot(album), before)

            code, text, _ = _cli(
                [*base, "--mode", "apply", "--changed-list", str(changed)], root
            )
            self.assertEqual(code, ak_exit.EXIT_OK, text)
            self.assertIn("Consistency changes:", text)
            self.assertIn(f"renamed to {_RENAMED_ONE}", text)
            self.assertIn("Album notices:", text)
            listed = changed.read_text(encoding="utf-8").splitlines()
            self.assertIn(str((album / _RENAMED_ONE).resolve()), listed)
            self.assertNotIn(str((album / "1.mp3").resolve()), listed)
            self.assertTrue((album / _RENAMED_ONE).is_file())
            self.assertEqual(fx.text_of(album / _RENAMED_ONE, "TRCK"), ["01/02"])

            run_dir = album / tl.RUN_FOLDER_NAME / "20261214T090000Z"
            manifest = tm.read_manifest(run_dir)
            entry = next(t for t in manifest.tracks if t.path == "1.mp3")
            self.assertEqual(entry.renamed_to, _RENAMED_ONE)
            assert entry.after is not None
            self.assertIn(f"renamed to {_RENAMED_ONE}", entry.after.consistency_changes)

            undone = root / "undone.txt"
            code, _, err = _cli(
                [
                    "--album",
                    str(album),
                    "--mode",
                    "undo",
                    "--track",
                    str(album / _RENAMED_ONE),
                    "--changed-list",
                    str(undone),
                ],
                root,
            )
            self.assertEqual(code, ak_exit.EXIT_OK, err)
            self.assertEqual(
                undone.read_text(encoding="utf-8").splitlines(),
                [str((album / "1.mp3").resolve())],
            )
            self.assertEqual(
                (album / "1.mp3").read_bytes(), before["1.mp3"], "track one restored"
            )
            code, _, err = _cli(
                [
                    "--album",
                    str(album),
                    "--mode",
                    "undo",
                    "--track",
                    str(album / "2.mp3"),
                ],
                root,
            )
            self.assertEqual(code, ak_exit.EXIT_OK, err)
            self.assertEqual(_snapshot(album), before)

    def test_apply_json_carries_changes_findings_and_rename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            rules = _rules_file(root, _RENAME_RULES)
            base = ["--album", str(album), "--rules", str(rules), "--mode", "apply"]
            code, out, _ = _cli([*base, "--dry-run", "--json"], root)
            self.assertEqual(code, ak_exit.EXIT_OK)
            dry = {t["path"]: t for t in json.loads(out)["tracks"]}
            self.assertEqual(dry["1.mp3"]["renamed_to"], _RENAMED_ONE)
            self.assertIn(
                f"rename to {_RENAMED_ONE}", dry["1.mp3"]["consistency_changes"]
            )

            code, out, _ = _cli([*base, "--json"], root)
            self.assertEqual(code, ak_exit.EXIT_OK)
            data = json.loads(out)
            tracks = {t["path"]: t for t in data["tracks"]}
            self.assertEqual(tracks["1.mp3"]["renamed_to"], _RENAMED_ONE)
            self.assertIn(
                "TRCK: '1' -> '01/02'", tracks["1.mp3"]["consistency_changes"]
            )
            checks = {f["check"] for f in tracks["2.mp3"]["consistency_findings"]}
            self.assertIn("whitespace", checks)
            self.assertTrue(data["notices"])

    def test_undo_by_original_name_after_a_rename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            before = _snapshot(album)
            rules = _rules_file(root, _RENAME_RULES)
            code, _, _ = _cli(
                ["--album", str(album), "--rules", str(rules), "--mode", "apply"], root
            )
            self.assertEqual(code, ak_exit.EXIT_OK)
            self.assertFalse((album / "1.mp3").exists())
            code, _, err = _cli(
                [
                    "--album",
                    str(album),
                    "--mode",
                    "undo",
                    "--track",
                    str(album / "1.mp3"),
                ],
                root,
            )
            self.assertEqual(code, ak_exit.EXIT_OK, err)
            self.assertEqual((album / "1.mp3").read_bytes(), before["1.mp3"])
            self.assertFalse((album / _RENAMED_ONE).exists())

    def test_apply_one_track_inspects_the_whole_album(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = _album(root)
            before = _snapshot(album)
            rules = _rules_file(root, _NO_RENAME_RULES)
            code, _, err = _cli(
                [
                    "--album",
                    str(album),
                    "--rules",
                    str(rules),
                    "--mode",
                    "apply",
                    "--track",
                    str(album / "1.mp3"),
                ],
                root,
            )
            self.assertEqual(code, ak_exit.EXIT_OK, err)
            self.assertEqual(fx.text_of(album / "1.mp3", "TRCK"), ["01/02"])
            self.assertEqual((album / "2.mp3").read_bytes(), before["2.mp3"])


class DryRunPreviewTest(unittest.TestCase):
    """The dry-run preview of Entry 1B writes, from plans with and without them."""

    def test_dry_run_lists_the_tag_version_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album = root / "Placeholder Artist" / "Placeholder Album"
            fx.write_mp3(
                album / "01 - Placeholder Artist - Song.mp3",
                {"TIT2": "Song", "TPE1": "Placeholder Artist", "TRCK": "01/01"},
                v2_version=3,
            )
            report = trun.apply_album(
                album,
                fx.rules(_NO_RENAME_RULES),
                dry_run=True,
                acquire_lock=run_lock.acquire,
                started=_NOW,
            )
            changes = report.outcomes[0][1].consistency_changes
            self.assertIn("ID3v2.3 tag: upgrade to ID3v2.4", changes)

    def test_an_entry_1a_plan_previews_no_consistency_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            track = fx.write_mp3(Path(tmp) / "1.mp3", {"TENC": "Encoder"})
            plan = ti.inspect_track(track, fx.rules(fx.ENTRY_1A_RULES))
            outcome = trun._dry_outcome(plan)
            self.assertEqual(outcome.status, tr.OutcomeStatus.CHANGED)
            self.assertEqual(outcome.consistency_changes, ())


class UndoTrackResolutionTest(unittest.TestCase):
    """`--track` resolves to one manifest entry, refusing an ambiguous name."""

    def test_a_name_two_entries_answer_to_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            undone = tr.TrackOutcome(status=tr.OutcomeStatus.CHANGED)
            manifest = tr.Manifest(
                run_id="20261214T090000Z",
                state=tr.RunState.COMPLETE,
                rules_digest="0" * 64,
                tracks=(
                    tr.ManifestTrack(
                        path="a.mp3",
                        before=None,
                        after=undone,
                        undone=True,
                        renamed_to="b.mp3",
                    ),
                    tr.ManifestTrack(path="b.mp3", before=None),
                ),
            )
            with self.assertRaises(te.AmbiguousTrackError) as raised:
                tu.undo_run(album, album, manifest, newest=True, track="b.mp3")
            self.assertIn("more than one track", str(raised.exception))
            with self.assertRaises(te.TrackNotInRunError):
                tu.undo_run(album, album, manifest, newest=True, track="c.mp3")


class ReportFormattingTest(unittest.TestCase):
    """Formatter branches that a live run reaches rarely."""

    def test_undo_note_is_reported_in_text_and_json(self) -> None:
        note = "left 9.mp3 in place: it differs from the track"
        report = tu.UndoReport(
            run_id="20261214T090000Z",
            newest=True,
            results=(tu.UndoTrackResult("1.mp3", tu.UndoStatus.UNDONE, note=note),),
        )
        album = Path("album")
        self.assertIn(note, trep.format_undo_text(report, album=album, prog="album.py"))
        data = json.loads(trep.format_undo_json(report, album=album))
        self.assertEqual(data["tracks"][0]["note"], note)


if __name__ == "__main__":
    unittest.main()
