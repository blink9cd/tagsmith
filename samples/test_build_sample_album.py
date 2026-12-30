"""Tests for `samples/build_sample_album.py` and the full hand-verification workflow.

Verifies that `build_sample_album.py --output <dir>` creates valid synthetic MP3s
with dirty frames, protected frames, and untypable characters, refuses non-empty or
file targets, and that running `tagsmith album` through `scan` -> `apply --dry-run`
-> `apply` -> `undo` succeeds and restores byte-for-byte identical MP3s.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mutagen.id3 import ID3

_SAMPLES = Path(__file__).resolve().parent
_PROJECT = _SAMPLES.parent
for _entry in (str(_SAMPLES), str(_PROJECT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import build_sample_album  # noqa: E402 - import follows samples sys.path bootstrap
import tagsmith  # noqa: E402 - import follows project sys.path bootstrap

#: Timeout in seconds for live subprocess runs.
_TIMEOUT_S = 60
#: The sample tracks' names as built, and after the opt-in rename.
_ORIGINAL_NAMES = (
    "01 Cafe - H2O.mp3",
    "02 Second Track.mp3",
    "03 - The Invented Quartet - Clean Track.mp3",
)
_RENAMED_NAMES = (
    "01 - The Invented Quartet - Cafe - H2O.mp3",
    "02 - The Invented Quartet - Don't Stop... Now.mp3",
    "03 - The Invented Quartet - Clean Track.mp3",
)
#: The stray APEv2 item value the ID3v2.4 standardization drops.
_STRAY_APE_VALUE = b"stray sample value"


def _snapshot_mp3s(album_dir: Path) -> dict[str, bytes]:
    """Return `{filename: raw_bytes}` for every MP3 directly inside *album_dir*."""
    return {path.name: path.read_bytes() for path in sorted(album_dir.glob("*.mp3"))}


def _run_tagsmith(args: list[str]) -> tuple[int, str, str]:
    """Run `tagsmith.main(args)` in-process and return `(code, stdout, stderr)`."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = tagsmith.main(args)
    return code, out.getvalue(), err.getvalue()


class BuildSampleAlbumTests(unittest.TestCase):
    """Tests for the sample album generator CLI and its output files."""

    def test_build_creates_valid_synthetic_mp3s_with_dirty_protected_and_chars(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "sample_album"
            code = build_sample_album.main(["--output", str(out_dir)])
            self.assertEqual(code, 0)
            mp3s = sorted(p.name for p in out_dir.glob("*.mp3"))
            self.assertEqual(len(mp3s), 3)

            first = ID3(out_dir / mp3s[0])
            # Non-standard frames present before apply.
            self.assertIn("TENC", first)
            self.assertIn("TXXX:Encoder", first)
            self.assertIn("COMM:Rip:eng", first)
            self.assertIn("COMM:MyNotes:eng", first)
            self.assertTrue(any(k.startswith("PRIV:") for k in first))
            # Hard-protected frames present.
            self.assertIn("TXXX:MP3GAIN_MINMAX", first)
            self.assertIn("USLT::eng", first)
            self.assertIn("APIC:Cover", first)
            self.assertIn("TSOA", first)
            # Consistency inputs: an ID3v2.3 tag, legacy names, and a stray APEv2 item.
            self.assertEqual(first.version, (2, 3, 0))
            self.assertEqual(mp3s, list(_ORIGINAL_NAMES))
            # Untypable characters present.
            self.assertIn("\u00e9", first["TIT2"].text[0])
            self.assertIn("\u2013", first["TIT2"].text[0])
            self.assertIn("\u2082", first["TIT2"].text[0])
            self.assertIn("\u00a0", first["TPE1"].text[0])
            self.assertIn("\u2019", first["TALB"].text[0])
            # APEv2 tail at end of file: an MP3Gain item beside a stray one.
            raw = (out_dir / mp3s[0]).read_bytes()
            self.assertIn(b"APETAGEX", raw[-64:])
            self.assertIn(b"MP3GAIN_MINMAX", raw[-160:])
            self.assertIn(_STRAY_APE_VALUE, raw[-160:])
            second = ID3(out_dir / mp3s[1])
            self.assertIn("(feat. ", second["TIT2"].text[0])
            self.assertIn("  ", second["TPE1"].text[0])

    def test_empty_existing_directory_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "empty_album"
            out_dir.mkdir()
            self.assertEqual(build_sample_album.main(["--output", str(out_dir)]), 0)
            self.assertEqual(len(list(out_dir.glob("*.mp3"))), 3)

    def test_non_empty_directory_is_refused_with_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "non_empty"
            out_dir.mkdir()
            (out_dir / "existing.txt").write_text(
                "keep", encoding="utf-8", newline="\n"
            )
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = build_sample_album.main(["--output", str(out_dir)])
            self.assertEqual(code, 2)
            self.assertIn("--output", err.getvalue())

    def test_file_at_output_is_refused_with_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a_file.txt"
            target.write_text("keep", encoding="utf-8", newline="\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = build_sample_album.main(["--output", str(target)])
            self.assertEqual(code, 2)
            self.assertIn("--output", err.getvalue())
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_help_shows_prerequisites_and_output_option(self) -> None:
        probe = (
            "import contextlib, io, pathlib, runpy, sys\n"
            "script, out_file = sys.argv[1], sys.argv[2]\n"
            "sys.argv = [script, '--help']\n"
            "out = io.StringIO()\n"
            "code = 0\n"
            "with contextlib.redirect_stdout(out):\n"
            "    try:\n"
            "        runpy.run_path(script, run_name='__main__')\n"
            "    except SystemExit as stop:\n"
            "        code = stop.code if isinstance(stop.code, int) else 1\n"
            "pathlib.Path(out_file).write_text("
            "out.getvalue(), encoding='utf-8', newline='\\n')\n"
            "raise SystemExit(code)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "help_out.txt"
            done = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    probe,
                    str(_SAMPLES / "build_sample_album.py"),
                    str(out_path),
                ],
                timeout=_TIMEOUT_S,
                check=False,
            )
            stdout = out_path.read_text(encoding="utf-8")
        self.assertEqual(done.returncode, 0)
        self.assertIn("--output", stdout)
        self.assertIn("Prerequisites:", stdout)


def _album_args(album_dir: Path, mode: str, *extra: str) -> list[str]:
    """Build a `tagsmith album` argument list for *mode* over *album_dir*."""
    return ["album", "--album", str(album_dir), "--mode", mode, *extra]


class SampleWorkflowTests(unittest.TestCase):
    """End-to-end sample workflow: scan -> apply --dry-run -> apply -> undo."""

    def _scan(self, album_dir: Path, rules: list[str]) -> None:
        """Scan read-only and check the field, character, and consistency findings."""
        code, scan_out, scan_err = _run_tagsmith(
            _album_args(album_dir, "scan", *rules, "--json")
        )
        self.assertEqual(code, 0, scan_err)
        scan_data = json.loads(scan_out)
        self.assertEqual(len(scan_data["tracks"]), 3)
        self.assertEqual(scan_data["dirty_tracks"], 2)
        self.assertEqual(scan_data["clean_tracks"], 1)
        self.assertTrue(
            any("differs from TALB" in line for line in scan_data["notices"])
        )
        renames = [track["rename_to"] for track in scan_data["tracks"]]
        self.assertEqual(renames, [*_RENAMED_NAMES[:2], None])
        self.assertFalse((album_dir / ".tagsmith").exists())

    def _assert_converged(self, album_dir: Path, rules: list[str]) -> None:
        """A second scan after apply finds nothing left to change (convergence)."""
        code, scan_out, scan_err = _run_tagsmith(
            _album_args(album_dir, "scan", *rules, "--json")
        )
        self.assertEqual(code, 0, scan_err)
        scan_data = json.loads(scan_out)
        self.assertEqual(scan_data["dirty_tracks"], 0)
        self.assertEqual([t["rename_to"] for t in scan_data["tracks"]], [None] * 3)

    def _check_first_track(self, path: Path) -> None:
        """Field removals and folds, then the ID3v2.4 upgrade and tail filter."""
        first_after = ID3(path)
        self.assertNotIn("TENC", first_after)
        self.assertNotIn("TXXX:Encoder", first_after)
        self.assertNotIn("COMM:Rip:eng", first_after)
        self.assertFalse(any(k.startswith("PRIV:") for k in first_after))
        self.assertEqual(first_after["TIT2"].text, ["Cafe - H2O"])
        self.assertEqual(first_after["TPE1"].text, ["The Invented Quartet"])
        self.assertEqual(first_after["TALB"].text, ["Sample's Album"])
        self.assertEqual(
            first_after["COMM:MyNotes:eng"].text, ["Don't touch this note"]
        )
        self.assertEqual(first_after["TXXX:MP3GAIN_MINMAX"].text, ["000,210"])
        self.assertEqual(
            first_after["USLT::eng"].text, "Caf\u00e9\u2019s lyrics stay untouched"
        )
        self.assertIn("APIC:Cover", first_after)
        self.assertEqual(first_after["TSOA"].text, ["Sample's Album"])
        # Consistency fixes, the ID3v2.4 upgrade, and the tail filter.
        self.assertEqual(first_after.version, (2, 4, 0))
        self.assertEqual(first_after["TRCK"].text, ["01/03"])
        self.assertEqual(str(first_after["TDRC"].text[0]), "2024")
        self.assertNotIn("TYER", first_after)
        tail = path.read_bytes()[-160:]
        self.assertIn(b"MP3GAIN_MINMAX", tail)
        self.assertNotIn(_STRAY_APE_VALUE, tail)

    def test_scan_dry_run_apply_and_undo_restores_byte_identical_mp3s(self) -> None:
        rules_path = _SAMPLES / "rules.toml"
        self.assertTrue(rules_path.is_file())
        rules = ["--rules", str(rules_path)]

        with tempfile.TemporaryDirectory() as tmp:
            album_dir = Path(tmp) / "sample_album"
            changed = Path(tmp) / "changed.txt"
            self.assertEqual(build_sample_album.main(["--output", str(album_dir)]), 0)
            before_bytes = _snapshot_mp3s(album_dir)

            # 1. --mode scan (read-only)
            self._scan(album_dir, rules)

            # 2. --mode apply --dry-run (writes nothing)
            code, dry_out, dry_err = _run_tagsmith(
                _album_args(album_dir, "apply", *rules, "--dry-run")
            )
            self.assertEqual(code, 0, dry_err)
            self.assertIn("dry run", dry_out.lower())
            self.assertIn(f"rename to {_RENAMED_NAMES[0]}", dry_out)
            self.assertFalse((album_dir / ".tagsmith").exists())
            self.assertEqual(_snapshot_mp3s(album_dir), before_bytes)

            # 3. --mode apply (field/text cleanup, consistency fixes, opt-in renames)
            code, apply_out, apply_err = _run_tagsmith(
                _album_args(album_dir, "apply", *rules, "--changed-list", str(changed))
            )
            self.assertEqual(code, 0, apply_err)
            self.assertIn("backup: .tagsmith/", apply_out)
            after_apply = _snapshot_mp3s(album_dir)
            self.assertEqual(tuple(after_apply), _RENAMED_NAMES)
            self.assertEqual(
                changed.read_text(encoding="utf-8").splitlines(),
                [str((album_dir / name).resolve()) for name in _RENAMED_NAMES[:2]],
            )
            self._check_first_track(album_dir / _RENAMED_NAMES[0])
            second_after = ID3(album_dir / _RENAMED_NAMES[1])
            self.assertEqual(second_after["TIT2"].text, ["Don't Stop... Now"])
            self.assertEqual(second_after["TPE1"].text, ["The Invented Quartet"])
            # The clean third track is untouched byte-for-byte.
            third = _ORIGINAL_NAMES[2]
            self.assertEqual(after_apply[third], before_bytes[third])
            self._assert_converged(album_dir, rules)

            # 4. --mode undo (renames reversed, bytes restored)
            code, undo_out, undo_err = _run_tagsmith(_album_args(album_dir, "undo"))
            self.assertEqual(code, 0, undo_err)
            self.assertIn("undone 2", undo_out)
            self.assertEqual(_snapshot_mp3s(album_dir), before_bytes)


if __name__ == "__main__":  # pragma: no cover - test suite entry point
    unittest.main()
