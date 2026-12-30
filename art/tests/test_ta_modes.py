"""`ta_modes`: wiring, the option table, and how each error becomes an exit."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import art  # noqa: E402 - import follows the sys.path bootstrap
import art_fixtures as af  # noqa: E402 - beside this module
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_find  # noqa: E402 - import follows the src sys.path bootstrap
import ta_modes  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from ak_album import LockHeldError  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyPlan  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import ProposalError, StripUnavailableError  # noqa: E402
from ts_errors import PeerRunNewerError  # noqa: E402
from ts_records import OutcomeStatus, TrackOutcome  # noqa: E402
from ts_undo import UndoReport  # noqa: E402

from art_cli_case import CliCase  # noqa: E402 - the shared album fixture


class WiringTest(unittest.TestCase):
    def test_real_wiring_reads_the_project_version(self) -> None:
        wiring = ta_modes.real_wiring()
        self.assertRegex(wiring.version, r"^\d+\.\d+")
        self.assertIs(wiring.environ, os.environ)
        self.assertIsNone(wiring.which("definitely-not-a-program-name"))
        self.assertEqual(wiring.now().tzinfo is not None, True)


class ErrorMessageTest(unittest.TestCase):
    def test_each_error_has_a_plain_message(self) -> None:
        cases = {
            ProposalError("proposal.jpg is missing"): "find again",
            StripUnavailableError("no jpegtran"): "libjpeg-turbo",
            PeerRunNewerError("run 2 is older than run(s) in .tagsmith: 3"): "3",
            LockHeldError("album is held"): "held",
        }
        for error, words in cases.items():
            with self.subTest(error=type(error).__name__):
                self.assertIn(words, ta_modes.error_message("art", error))

    def test_a_generic_error_is_prefixed_only(self) -> None:
        self.assertEqual(ta_modes.error_message("art", ValueError("x")), "art: x")


class MappedErrorsTest(CliCase):
    def _raising(
        self, target: object, name: str, error: BaseException
    ) -> tuple[int, str]:
        with mock.patch.object(target, name, side_effect=error):
            code, _out, err = self.run_art(*self.argv)
        return code, err

    argv: tuple[str, ...] = ("--mode", "find", "--force")

    def test_find_errors_exit_2(self) -> None:
        for error in (
            ProposalError("bad"),
            StripUnavailableError("no jpegtran"),
            LockHeldError("held"),
        ):
            with self.subTest(error=type(error).__name__):
                code, err = self._raising(ta_find, "find_album", error)
                self.assertEqual(code, 2)
                self.assertIn(str(error)[:3], err)

    def test_undo_peer_run_newer_names_the_run(self) -> None:
        self.argv = ("--mode", "undo")
        code, err = self._raising(
            ta_undo, "undo_album_art", PeerRunNewerError("run 1 is older: 2")
        )
        self.assertEqual(code, 2)
        self.assertIn("run 1 is older: 2", err)

    def test_find_not_needed_and_no_query(self) -> None:
        af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/jpeg", af.jpeg_bytes(1000, 1000), "")],
            frames={"TPE2": "Band", "TALB": "Record"},
        )
        code, out, _err = self.run_art("--mode", "find")
        self.assertEqual(code, 0)
        self.assertIn("nothing to find", out)
        bare = self.album.parent / "Bare"
        bare.mkdir()
        af.write_mp3_with_pictures(bare / "01.mp3", [])
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = art.main(
                ["--album", str(bare), "--mode", "find"], wiring=self.wiring()
            )
        self.assertEqual(code, 2)
        self.assertIn("album artist", err.getvalue())

    def _apply_with(self, **fields: object) -> tuple[int, str, str]:
        plan = ApplyPlan(self.album, (), None, ())
        base = ta_apply.ArtApplyReport(self.album, "run", False, plan)
        report = ta_apply.ArtApplyReport(
            **{**base.__dict__, **fields}  # type: ignore[arg-type]
        )
        with mock.patch.object(ta_apply, "apply_album_art", return_value=report):
            return self.run_art("--mode", "apply")

    def test_apply_report_fields_become_exits(self) -> None:
        cases = (
            ({"sidecar_error": "folder.jpg: OSError: full"}, 1, "folder.jpg"),
            ({"proposal_error": "could not keep"}, 1, "could not keep"),
            ({"record_error": "manifest not written"}, 3, "manifest not written"),
            ({"interrupted": True}, 130, "interrupted"),
            ({"not_reached": ("01.mp3",)}, 1, "01.mp3"),
        )
        for fields, code, words in cases:
            with self.subTest(fields=fields):
                got, out, err = self._apply_with(**fields)
                self.assertEqual(got, code)
                self.assertIn(words, out + err)

    def test_apply_error_track_exits_1(self) -> None:
        outcome = TrackOutcome(status=OutcomeStatus.ERROR, error="boom")
        got, out, _err = self._apply_with(outcomes=(("01.mp3", outcome),))
        self.assertEqual(got, 1)
        self.assertIn("boom", out)

    def test_undo_errors_exit_1(self) -> None:
        report = ta_undo.ArtUndoReport(
            UndoReport("run", True, ()),
            ta_undo.SidecarUndo((), ("folder.jpg: changed since the run",)),
        )
        with mock.patch.object(ta_undo, "undo_album_art", return_value=report):
            code, out, _err = self.run_art("--mode", "undo")
        self.assertEqual(code, 1)
        self.assertIn("folder.jpg", out)
        # The counts line agrees with the exit code: the sidecar error is counted.
        self.assertIn("already undone 0 · errors 1\n", out)

    def test_accept_refusal_exits_2_and_error_exits_1(self) -> None:
        stray = self.album / ".tagsmith-art" / "stray"
        stray.mkdir(parents=True)
        code, out, _err = self.run_art("--mode", "accept")
        self.assertEqual(code, 2)
        self.assertIn("refused", out)
        report = ta_modes.ts_accept.AcceptReport(
            True, False, ("r",), (), error="could not remove"
        )
        with mock.patch.object(ta_modes.ts_accept, "accept_album", return_value=report):
            code, _out, _err = self.run_art("--mode", "accept")
        self.assertEqual(code, 1)

    def test_prune_errors_exit_1(self) -> None:
        report = mock.Mock(
            errors=1, rows=(), fixes=(), removed=0, kept=0, dry_run=False
        )
        with mock.patch.object(ta_modes.ts_prune, "prune_album", return_value=report):
            code, _out, _err = self.run_art("--mode", "prune")
        self.assertEqual(code, 1)

    def test_refuse_misplaced_is_silent_for_valid_use(self) -> None:
        parser = art.build_parser("art")
        args = parser.parse_args(["--album", "x", "--mode", "apply", "--square"])
        ta_modes.refuse_misplaced(parser, args)
        self.assertIsInstance(args, argparse.Namespace)

    def test_json_never_carries_the_token(self) -> None:
        sources = self.album.parent / "sources.toml"
        sources.write_text(
            '[discogs]\ntoken = "tok-SECRET-1234"\n', encoding="utf-8", newline="\n"
        )
        sources.chmod(0o600)
        code, out, err = self.run_art(
            "--mode", "find", "--force", "--json", "--sources", str(sources)
        )
        self.assertEqual(code, 0)
        self.assertNotIn("tok-SECRET-1234", out + err)
        self.assertEqual(json.loads(out)["outcome"], "nothing_found")
