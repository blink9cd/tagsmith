"""Tests for `build_health_sample.py` and end-to-end sample verification."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent)]

import build_health_sample as sample  # noqa: E402 - import follows bootstrap
import health  # noqa: E402 - import follows bootstrap


class BuildHealthSampleTest(unittest.TestCase):
    """Verify the sample builder and scan -> apply -> undo round-trip."""

    def test_sample_scan_apply_and_undo_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp).resolve() / "sample"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(sample.main(["--output", str(out_dir)]), 0)
            self.assertIn("built", buf.getvalue())

            album = out_dir / "Album"
            rules = out_dir / "rules.toml"
            track1 = album / "01 First Song.mp3"
            orig_bytes = track1.read_bytes()

            # Scan genres.
            scan_out = io.StringIO()
            with contextlib.redirect_stdout(scan_out):
                code = health.main(
                    [
                        "--album",
                        str(album),
                        "--mode",
                        "scan",
                        "--check",
                        "genres",
                        "--rules",
                        str(rules),
                    ]
                )
            self.assertEqual(code, 0)
            self.assertIn(
                "albums 1 · corrupt 0 · fake320 0 · gain 0 · duplicates 0 · genres 2 · unmapped 1 · errors 0",
                scan_out.getvalue().strip().splitlines()[-1],
            )

            # Apply genres.
            apply_out = io.StringIO()
            with contextlib.redirect_stdout(apply_out):
                code_a = health.main(
                    [
                        "--album",
                        str(album),
                        "--mode",
                        "apply",
                        "--check",
                        "genres",
                        "--rules",
                        str(rules),
                    ]
                )
            self.assertEqual(code_a, 0)
            self.assertIn(
                "changed 1 · unchanged 1 · errors 0",
                apply_out.getvalue().strip().splitlines()[-1],
            )

            # Undo genres restores exact original bytes.
            undo_out = io.StringIO()
            with contextlib.redirect_stdout(undo_out):
                code_u = health.main(
                    [
                        "--album",
                        str(album),
                        "--mode",
                        "undo",
                        "--check",
                        "genres",
                    ]
                )
            self.assertEqual(code_u, 0)
            self.assertIn(
                "undone 1 · unchanged 0 · errors 0",
                undo_out.getvalue().strip().splitlines()[-1],
            )
            self.assertEqual(track1.read_bytes(), orig_bytes)

    def test_existing_output_refused_and_help(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp).resolve()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(sample.main(["--output", str(existing)]), 2)
            self.assertIn("exists", err.getvalue())

        help_out = io.StringIO()
        with contextlib.redirect_stdout(help_out), self.assertRaises(SystemExit):
            sample.main(["--help"])
        self.assertIn("--output", help_out.getvalue())
        self.assertNotIn("(default: None)", help_out.getvalue())

        # Pin the formatter override against pre-3.13 argparse behavior where
        # ArgumentDefaultsHelpFormatter appends "(default: None)" on required args.
        parser = sample.build_parser()
        formatter = parser.formatter_class(prog="sample")
        req_action = next(a for a in parser._actions if "--output" in a.option_strings)
        self.assertEqual(formatter._get_help_string(req_action), req_action.help)
        opt_action = next(a for a in parser._actions if "--help" in a.option_strings)
        self.assertIsNotNone(formatter._get_help_string(opt_action))


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
