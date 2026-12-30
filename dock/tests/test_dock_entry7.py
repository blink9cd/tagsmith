"""Tests for Entry 7 Dock self-sufficiency: dispatch modes, manifest, and real flows.

Covers ``choose-cover`` (with off-square crop previews), ``choose-cover-center`` /
``choose-cover-split``, ``find-cover``, ``clear-backups``, ``prune-backups``,
``art-sweep``, ``art-sweep-find``, ``clear-library-backups``, the grouped ``Library``
toolbar menu, and ``actions.run.tracks`` error fields.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, dock_kit, and tools on sys.path
import td_compound  # noqa: E402 - dock/src inserted above
import td_dispatch  # noqa: E402 - dock/src inserted above


def _record_argv(bucket: list[list[str]]) -> td_dispatch.Callable[[list[str]], int]:
    """Return a runner that appends each argv to *bucket* and exits 0."""

    def _run(argv: list[str]) -> int:
        bucket.append(argv)
        return 0

    return _run


def _record_path(bucket: list[Path]) -> td_dispatch.Callable[[Path], int]:
    """Return a refresh callback that appends each path to *bucket* and exits 0."""

    def _refresh(path: Path) -> int:
        bucket.append(path)
        return 0

    return _refresh


def _reply_capture(
    bucket: list[list[str]], replies: list[tuple[int, str]]
) -> td_compound.CaptureRunner:
    """Return a capture runner that records *argv* in *bucket* and pops *replies*."""

    def _capture(argv: list[str]) -> tuple[int, str]:
        bucket.append(argv)
        return replies.pop(0)

    return _capture


def _j(**fields: object) -> str:
    """Encode *fields* as a compact JSON object string for test fixtures."""
    return json.dumps(fields)


class Entry7DispatchTest(unittest.TestCase):
    """Unit tests for every new Entry 7 dispatch mode in ``td_dispatch`` and ``td_compound``."""

    def test_choose_cover_passes_file_and_optional_auto_tag_refresh(self) -> None:
        seen: list[list[str]] = []
        refreshed: list[Path] = []
        album = Path("/Music/Artist/Album")
        cover = Path("/Pictures/front.jpg")

        code = td_dispatch.main(
            [
                "--dispatch",
                "choose-cover",
                "--item",
                str(album),
                "--file",
                str(cover),
                "--auto-tag-refresh",
            ],
            runner=_record_argv(seen),
            refresh_fn=_record_path(refreshed),
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            seen[0][2:10],
            [
                "art",
                "--mode",
                "apply",
                "--album",
                str(album),
                "--cover",
                str(cover),
                "--progress-lines",
            ],
        )
        self.assertIn("--changed-list", seen[0])
        self.assertEqual(len(refreshed), 1)

    def test_choose_cover_without_file_or_file_on_other_mode_returns_2(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(
                td_dispatch.main(["--dispatch", "choose-cover", "--item", "/a"]), 2
            )
            self.assertEqual(
                td_dispatch.main(
                    ["--dispatch", "run", "--item", "/a", "--file", "/c.jpg"]
                ),
                2,
            )
            self.assertEqual(
                td_dispatch.main(["--dispatch", "sweep", "--file", "/c.jpg"]), 2
            )
        with self.assertRaises(ValueError):
            td_dispatch.item_argv("choose-cover", Path("/a"))

    def test_choose_cover_crops_dispatch_preview_and_support_refresh(self) -> None:
        album = Path("/Music/Artist/Album")
        for mode, crop in (
            ("choose-cover-center", "center"),
            ("choose-cover-split", "split"),
        ):
            with self.subTest(mode=mode):
                seen: list[list[str]] = []
                refreshed: list[Path] = []
                code = td_dispatch.main(
                    [
                        "--dispatch",
                        mode,
                        "--item",
                        str(album),
                        "--auto-tag-refresh",
                    ],
                    runner=_record_argv(seen),
                    refresh_fn=_record_path(refreshed),
                )
                self.assertEqual(code, 0)
                self.assertEqual(
                    seen[0][2:12],
                    [
                        "art",
                        "--mode",
                        "apply",
                        "--album",
                        str(album),
                        "--cover",
                        "preview",
                        "--crop",
                        crop,
                        "--progress-lines",
                    ],
                )
                self.assertIn("--changed-list", seen[0])
                self.assertEqual(len(refreshed), 1)

    def test_find_cover_emits_summary_for_all_outcomes(self) -> None:
        cases: tuple[tuple[str, str], ...] = (
            (
                json.dumps(
                    {
                        "outcome": "proposed",
                        "proposal": {"crop": "none", "images": ["proposal.jpg"]},
                    }
                ),
                "proposed 1 · proposed big 0 · not found 0 · undo tags 0 · undo art 1",
            ),
            (
                json.dumps(
                    {
                        "outcome": "proposed",
                        "proposal": {
                            "crop": "center",
                            "images": ["proposal-center.jpg", "proposal-split.jpg"],
                        },
                    }
                ),
                "proposed 0 · proposed big 1 · not found 0 · undo tags 0 · undo art 1",
            ),
            (
                json.dumps({"outcome": "nothing_found", "proposal": None}),
                "proposed 0 · proposed big 0 · not found 1 · undo tags 0 · undo art 1",
            ),
            (
                json.dumps({"outcome": "not_needed", "proposal": None}),
                "proposed 0 · proposed big 0 · not found 0 · undo tags 0 · undo art 1",
            ),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw[:20]):
                seen: list[list[str]] = []
                out = io.StringIO()
                code = td_compound.run_find_cover(
                    Path("/Music/Artist/Album"),
                    script=td_dispatch.TAGSMITH_SCRIPT,
                    python="py",
                    capture_runner=_reply_capture(seen, [(0, raw)]),
                    undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 1)),
                    out=out,
                )
                self.assertEqual(code, 0)
                self.assertIn("--force", seen[0])
                self.assertIn("--json", seen[0])
                self.assertEqual(out.getvalue().strip(), expected)

    def test_find_cover_nonzero_returns_code_without_summary(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = td_dispatch.main(
                ["--dispatch", "find-cover", "--item", "/Music/Artist/Album"],
                capture_runner=lambda _argv: (2, ""),
            )
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")

    def test_clear_backups_combines_halves_and_handles_edge_cases(self) -> None:
        seen: list[list[str]] = []
        replies = [
            (0, json.dumps({"found": False, "refused": False, "error": None})),
            (0, json.dumps({"found": True, "refused": False, "error": None})),
            (0, json.dumps({"found": False, "refused": False, "error": None})),
        ]
        out = io.StringIO()
        code = td_compound.run_clear_backups(
            Path("/Music/Artist/Album"),
            script=td_dispatch.TAGSMITH_SCRIPT,
            python="py",
            capture_runner=_reply_capture(seen, replies),
            undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
            out=out,
        )
        self.assertEqual(code, 0)
        self.assertEqual([cmd[2] for cmd in seen], ["identify", "art", "album"])
        self.assertEqual(
            out.getvalue().strip(),
            "cleared 1 · refused 0 · errors 0 · undo tags 0 · undo art 0",
        )

        # Refusal, explicit error, non-JSON error, non-JSON ok, and exit-only failure.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(
                td_compound._accept_half(
                    "art",
                    2,
                    json.dumps(
                        {"found": True, "refused": True, "refusals": ["bad track"]}
                    ),
                ),
                (0, 1, 0, 2),
            )
            self.assertEqual(
                td_compound._accept_half(
                    "tags",
                    1,
                    json.dumps({"found": True, "refused": False, "error": "disk full"}),
                ),
                (0, 0, 1, 1),
            )
            self.assertEqual(td_compound._accept_half("art", 2, ""), (0, 0, 1, 2))
            self.assertEqual(td_compound._accept_half("art", 0, "[]"), (0, 0, 1, 1))
            self.assertEqual(
                td_compound._accept_half(
                    "tags", 1, json.dumps({"found": True, "refused": False})
                ),
                (0, 0, 1, 1),
            )
        self.assertIn("bad track", err.getvalue())
        self.assertIn("disk full", err.getvalue())

        out_fail = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()):
            fail_code = td_compound.run_clear_backups(
                Path("/Music/Artist/Album"),
                script=td_dispatch.TAGSMITH_SCRIPT,
                python="py",
                capture_runner=_reply_capture(
                    [],
                    [
                        (0, json.dumps({"found": False, "refused": False})),
                        (
                            2,
                            json.dumps(
                                {"found": True, "refused": True, "refusals": ["x"]}
                            ),
                        ),
                        (0, json.dumps({"found": False, "refused": False})),
                    ],
                ),
                undo_suffix_fn=lambda _p: (),
                out=out_fail,
            )
        self.assertEqual(fail_code, 2)

    def test_prune_backups_sums_halves_and_handles_errors(self) -> None:
        seen: list[list[str]] = []
        replies = [
            (0, json.dumps({"removed": 0, "kept": 0, "errors": 0})),
            (0, json.dumps({"removed": 2, "kept": 1, "errors": 0})),
            (0, json.dumps({"removed": 1, "kept": 2, "errors": 0})),
        ]
        out = io.StringIO()
        code = td_compound.run_prune_backups(
            Path("/Music/Artist/Album"),
            script=td_dispatch.TAGSMITH_SCRIPT,
            python="py",
            capture_runner=_reply_capture(seen, replies),
            undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 1)),
            out=out,
        )
        self.assertEqual(code, 0)
        self.assertEqual([cmd[2] for cmd in seen], ["identify", "art", "album"])
        self.assertEqual(
            out.getvalue().strip(),
            "removed 3 · kept 3 · errors 0 · undo tags 0 · undo art 1",
        )

        # Non-JSON error + non-JSON exit 0 (all 3 halves report invalid/error).
        out2 = io.StringIO()
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            code2 = td_compound.run_prune_backups(
                Path("/Music/Artist/Album"),
                script=td_dispatch.TAGSMITH_SCRIPT,
                python="py",
                capture_runner=_reply_capture([], [(0, ""), (0, ""), (1, "")]),
                undo_suffix_fn=lambda _p: (),
                out=out2,
            )
        self.assertEqual(code2, 1)
        self.assertEqual(out2.getvalue().strip(), "removed 0 · kept 0 · errors 3")

        out3 = io.StringIO()
        code3 = td_compound.run_prune_backups(
            Path("/Music/Artist/Album"),
            script=td_dispatch.TAGSMITH_SCRIPT,
            python="py",
            capture_runner=_reply_capture(
                [],
                [
                    (0, json.dumps({"removed": 0, "kept": 0, "errors": 0})),
                    (0, json.dumps({"removed": 0, "kept": 0, "errors": 1})),
                    (0, json.dumps({"removed": 0, "kept": 0, "errors": 0})),
                ],
            ),
            undo_suffix_fn=lambda _p: (),
            out=out3,
        )
        self.assertEqual(code3, 1)

    def test_art_sweep_apply_and_find_dispatch_and_refresh_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            seen: list[list[str]] = []
            refreshed: list[Path] = []
            code = td_dispatch.main(
                [
                    "--dispatch",
                    "art-sweep",
                    "--library",
                    str(lib),
                    "--auto-tag-refresh",
                ],
                runner=_record_argv(seen),
                refresh_fn=_record_path(refreshed),
            )
            self.assertEqual(code, 0)
            self.assertEqual(
                seen[0][2:7], ["art-sweep", "--mode", "apply", "--library", str(lib)]
            )
            self.assertIn("--changed-list", seen[0])
            self.assertEqual(len(refreshed), 1)

            seen.clear()
            refreshed.clear()
            code_find = td_dispatch.main(
                [
                    "--dispatch",
                    "art-sweep-find",
                    "--library",
                    str(lib),
                    "--auto-tag-refresh",
                ],
                runner=_record_argv(seen),
                refresh_fn=_record_path(refreshed),
            )
            self.assertEqual(code_find, 0)
            self.assertEqual(
                seen[0][2:7], ["art-sweep", "--mode", "find", "--library", str(lib)]
            )
            self.assertNotIn("--changed-list", seen[0])
            self.assertEqual(refreshed, [])

    def test_clear_library_backups_combines_and_handles_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            seen: list[list[str]] = []
            replies = [
                (0, json.dumps({"cleared": 0, "refused_albums": 0, "errors": 0})),
                (0, json.dumps({"cleared": 3, "refused_albums": 0, "errors": 0})),
                (1, json.dumps({"cleared": 2, "refused_albums": 1, "errors": 0})),
            ]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = td_dispatch.main(
                    ["--dispatch", "clear-library-backups", "--library", str(lib)],
                    capture_runner=_reply_capture(seen, replies),
                )
            self.assertEqual(code, 1)
            self.assertEqual(
                [cmd[2] for cmd in seen], ["identify-sweep", "art-sweep", "sweep"]
            )
            self.assertEqual(out.getvalue().strip(), "cleared 5 · refused 1 · errors 0")

            # Exit-only failure, non-JSON error, non-JSON ok, clean exit 0, refused exit 0.
            cases: tuple[tuple[list[tuple[int, str]], int, str], ...] = (
                (
                    [
                        (0, _j(cleared=0, refused_albums=0, errors=0)),
                        (1, _j(cleared=0, refused_albums=0, errors=0)),
                        (0, ""),
                    ],
                    1,
                    "cleared 0 · refused 0 · errors 2",
                ),
                ([(0, ""), (2, ""), (0, "")], 2, "cleared 0 · refused 0 · errors 3"),
                (
                    [
                        (0, _j(cleared=0, refused_albums=0, errors=0)),
                        (0, _j(cleared=1, refused_albums=0, errors=0)),
                        (0, _j(cleared=0, refused_albums=0, errors=0)),
                    ],
                    0,
                    "cleared 1 · refused 0 · errors 0",
                ),
                (
                    [
                        (0, _j(cleared=0, refused_albums=0, errors=0)),
                        (0, _j(cleared=0, refused_albums=1, errors=0)),
                        (0, _j(cleared=0, refused_albums=0, errors=0)),
                    ],
                    1,
                    "cleared 0 · refused 1 · errors 0",
                ),
            )
            for case_replies, expected_code, expected_out in cases:
                out_case = io.StringIO()
                rc = td_compound.run_clear_library_backups(
                    lib,
                    script=td_dispatch.TAGSMITH_SCRIPT,
                    capture_runner=_reply_capture([], list(case_replies)),
                    out=out_case,
                )
                self.assertEqual(rc, expected_code)
                self.assertEqual(out_case.getvalue().strip(), expected_out)

    def test_capture_argv_and_undo_suffix_error_notice(self) -> None:
        code, stdout = td_compound.capture_argv(
            [sys.executable, "-I", "-c", "print('hello')"], timeout_s=10.0
        )
        self.assertEqual(code, 0)
        self.assertEqual(stdout.strip(), "hello")

        timeout_code, timeout_out = td_compound.capture_argv(
            [sys.executable, "-I", "-c", "import time; time.sleep(5)"], timeout_s=0.05
        )
        self.assertEqual(timeout_code, 124)
        self.assertEqual(timeout_out, "")

        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            mock.patch.object(
                td_compound.ts_undo_state,
                "undo_state_counts",
                side_effect=OSError("no access"),
            ),
        ):
            self.assertEqual(td_compound._undo_suffix(Path("/no/such/album")), ())
        self.assertIn("no access", err.getvalue())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
