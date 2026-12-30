"""Tests for Entry 8 dispatch modes and ``td_scan.py`` helpers in Tagsmith Dock.

Covers ``td_scan.py`` (``run_scan_album``, ``relative_track_path``,
``use_track_cover_argv``, ``undo_track_tags_argv``, ``sweep_argv``) and all 7 new
dispatch modes in ``td_dispatch.py``.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, dock_kit, and tools on sys.path
import td_compound  # noqa: E402 - dock/src inserted above
import td_dispatch  # noqa: E402 - dock/src inserted above
import td_scan  # noqa: E402 - dock/src inserted above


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


class TdScanUnitTest(unittest.TestCase):
    """Unit tests for ``td_scan.py`` helpers and ``run_scan_album``."""

    def test_run_scan_album_summarizes_dirty_tracks_findings_and_undo(self) -> None:
        seen: list[list[str]] = []
        buf = io.StringIO()
        code = td_scan.run_scan_album(
            Path("/Music/Artist/Album"),
            script=Path("/proj/tagsmith.py"),
            python="py",
            capture_runner=_reply_capture(
                seen,
                [
                    (0, _j(dirty_tracks=3, clean_tracks=5)),
                    (
                        0,
                        _j(
                            findings=[
                                {"check": "oversized", "detail": "too big"},
                                {"check": "off_square", "detail": "wide"},
                            ]
                        ),
                    ),
                ],
            ),
            undo_suffix_fn=lambda _p: (("undo tags", 1), ("undo art", 0)),
            out=buf,
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            buf.getvalue().strip(),
            "tags dirty 3 · art findings 2 · undo tags 1 · undo art 0",
        )
        self.assertEqual(seen[0][2:5], ["album", "--mode", "scan"])
        self.assertIn("--json", seen[0])
        self.assertEqual(seen[1][2:5], ["art", "--mode", "scan"])
        self.assertIn("--json", seen[1])

    def test_run_scan_album_handles_nonzero_and_malformed_json(self) -> None:
        seen: list[list[str]] = []
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = td_scan.run_scan_album(
                Path("/Music/Artist/Album"),
                script=Path("/proj/tagsmith.py"),
                python="py",
                capture_runner=_reply_capture(
                    seen,
                    [
                        (0, "not-json"),
                        (0, _j(findings="not-a-list")),
                    ],
                ),
                undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
                out=buf,
            )
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON", err.getvalue())
        self.assertEqual(
            buf.getvalue().strip(),
            "tags dirty 0 · art findings 0 · undo tags 0 · undo art 0",
        )

        # Art invalid JSON on exit 0 also returns 1 (both when tags ok and when tags failed).
        buf2 = io.StringIO()
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            code2 = td_scan.run_scan_album(
                Path("/Music/Artist/Album"),
                script=Path("/proj/tagsmith.py"),
                python="py",
                capture_runner=_reply_capture(
                    [],
                    [
                        (0, _j(dirty_tracks=True)),
                        (0, ""),
                    ],
                ),
                undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
                out=buf2,
            )
        self.assertEqual(code2, 1)
        self.assertIn("invalid JSON", err2.getvalue())

        buf2b = io.StringIO()
        err2b = io.StringIO()
        with contextlib.redirect_stderr(err2b):
            code2b = td_scan.run_scan_album(
                Path("/Music/Artist/Album"),
                script=Path("/proj/tagsmith.py"),
                python="py",
                capture_runner=_reply_capture([], [(2, ""), (0, "[]")]),
                undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
                out=buf2b,
            )
        self.assertEqual(code2b, 2)

        # Non-zero exit code from either half is propagated.
        buf3 = io.StringIO()
        code3 = td_scan.run_scan_album(
            Path("/Music/Artist/Album"),
            script=Path("/proj/tagsmith.py"),
            python="py",
            capture_runner=_reply_capture([], [(2, ""), (1, "")]),
            undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
            out=buf3,
        )
        self.assertEqual(code3, 2)

        buf4 = io.StringIO()
        code4 = td_scan.run_scan_album(
            Path("/Music/Artist/Album"),
            script=Path("/proj/tagsmith.py"),
            python="py",
            capture_runner=_reply_capture([], [(0, _j(dirty_tracks=1)), (2, "")]),
            undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
            out=buf4,
        )
        self.assertEqual(code4, 2)

    def test_relative_track_path_and_track_argv_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Album"
            disc = album / "Disc 1"
            disc.mkdir(parents=True)
            track = disc / "01.mp3"
            track.write_bytes(b"")
            outside = root / "other.mp3"
            outside.write_bytes(b"")

            self.assertEqual(td_scan.relative_track_path(album, track), "Disc 1/01.mp3")
            script = Path("/proj/tagsmith.py")
            cover_argv = td_scan.use_track_cover_argv(
                album, track, python="py", script=script
            )
            self.assertEqual(
                cover_argv,
                [
                    "py",
                    str(script),
                    "art",
                    "--mode",
                    "apply",
                    "--album",
                    str(album),
                    "--cover",
                    "track:Disc 1/01.mp3",
                    "--progress-lines",
                ],
            )
            undo_argv = td_scan.undo_track_tags_argv(
                album, track, python="py", script=script
            )
            self.assertEqual(
                undo_argv,
                [
                    "py",
                    str(script),
                    "album",
                    "--mode",
                    "undo",
                    "--album",
                    str(album),
                    "--pending",
                    "--track",
                    str(track),
                    "--progress-lines",
                ],
            )
            with self.assertRaises(ValueError):
                td_scan.relative_track_path(album, outside)
            with self.assertRaises(ValueError):
                td_scan.relative_track_path(album, album)


class Entry8DispatchTest(unittest.TestCase):
    """Unit tests for all 7 new Entry 8 dispatch modes in ``td_dispatch``."""

    def test_scan_album_dispatches_through_td_scan(self) -> None:
        seen: list[list[str]] = []
        buf = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(buf),
        ):
            album = Path(tmp).resolve()
            code = td_dispatch.main(
                ["--dispatch", "scan-album", "--item", str(album)],
                capture_runner=_reply_capture(
                    seen,
                    [(0, _j(dirty_tracks=1)), (0, _j(findings=[]))],
                ),
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(seen), 2)
        self.assertEqual(
            buf.getvalue().strip(),
            "tags dirty 1 · art findings 0 · undo tags 0 · undo art 0",
        )

    def test_use_track_cover_and_undo_track_tags_dispatch_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Album"
            album.mkdir()
            track = album / "01.mp3"
            track.write_bytes(b"")
            outside = root / "outside.mp3"
            outside.write_bytes(b"")

            seen: list[list[str]] = []
            refreshed: list[Path] = []
            code = td_dispatch.main(
                [
                    "--dispatch",
                    "use-track-cover",
                    "--item",
                    str(album),
                    "--file",
                    str(track),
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
                    "track:01.mp3",
                    "--progress-lines",
                ],
            )
            self.assertIn("--changed-list", seen[0])
            self.assertEqual(len(refreshed), 1)

            seen.clear()
            refreshed.clear()
            code2 = td_dispatch.main(
                [
                    "--dispatch",
                    "undo-track-tags",
                    "--item",
                    str(album),
                    "--file",
                    str(track),
                    "--auto-tag-refresh",
                ],
                runner=_record_argv(seen),
                refresh_fn=_record_path(refreshed),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(
                seen[0][2:11],
                [
                    "album",
                    "--mode",
                    "undo",
                    "--album",
                    str(album),
                    "--pending",
                    "--track",
                    str(track),
                    "--progress-lines",
                ],
            )
            self.assertIn("--changed-list", seen[0])
            self.assertEqual(len(refreshed), 1)

            # Outside-album files and missing --file are refused with exit 2.
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                for mode in ("use-track-cover", "undo-track-tags"):
                    self.assertEqual(
                        td_dispatch.main(["--dispatch", mode, "--item", str(album)]),
                        2,
                    )
                    self.assertEqual(
                        td_dispatch.main(
                            [
                                "--dispatch",
                                mode,
                                "--item",
                                str(album),
                                "--file",
                                str(outside),
                            ]
                        ),
                        2,
                    )
                    with self.assertRaises(ValueError):
                        td_dispatch.item_argv(mode, album)

    def test_global_scan_and_restart_sweep_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            cases: tuple[tuple[str, list[str], bool], ...] = (
                (
                    "scan-library-tags",
                    ["sweep", "--mode", "scan", "--library", str(lib)],
                    False,
                ),
                (
                    "scan-library-art",
                    ["art-sweep", "--mode", "scan", "--library", str(lib)],
                    False,
                ),
                (
                    "restart-sweep",
                    ["sweep", "--mode", "apply", "--restart", "--library", str(lib)],
                    True,
                ),
                (
                    "restart-art-sweep",
                    [
                        "art-sweep",
                        "--mode",
                        "apply",
                        "--restart",
                        "--library",
                        str(lib),
                    ],
                    True,
                ),
            )
            for mode, expected_args, expects_refresh in cases:
                with self.subTest(mode=mode):
                    seen: list[list[str]] = []
                    refreshed: list[Path] = []
                    code = td_dispatch.main(
                        [
                            "--dispatch",
                            mode,
                            "--library",
                            str(lib),
                            "--auto-tag-refresh",
                        ],
                        runner=_record_argv(seen),
                        refresh_fn=_record_path(refreshed),
                    )
                    self.assertEqual(code, 0)
                    self.assertEqual(seen[0][2 : 2 + len(expected_args)], expected_args)
                    if expects_refresh:
                        self.assertIn("--changed-list", seen[0])
                        self.assertEqual(len(refreshed), 1)
                    else:
                        self.assertNotIn("--changed-list", seen[0])
                        self.assertEqual(refreshed, [])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
