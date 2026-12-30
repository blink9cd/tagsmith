"""Tests for the top-level `tagsmith.py` dispatcher.

In-process cases replace `_load_main` with a fake so no sub-tool runs. Subprocess
cases verify `--help` parity between `tagsmith.py <cmd> --help` and standalone
`<cmd>/<cmd>.py --help`, lazy loading (loading `album` does not import `sweep`),
and real end-to-end dispatch of `art`, `art-sweep`, `sweep`, `health`, `identify`, and
`identify-sweep`.
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

_READER_DIR = str(_HERE / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith  # noqa: E402 - import follows project root sys.path bootstrap
import tagsmith_project  # noqa: E402 - import follows reader sys.path bootstrap

#: Timeout in seconds for each subprocess CLI smoke call.
_SUBPROCESS_TIMEOUT_S = 60

#: Child script that loads `album` via `tagsmith` and writes any `sweep` modules to a file.
_ALBUM_ONLY_CHILD = """
import pathlib, sys
sys.path.insert(0, sys.argv[1])
import tagsmith
tagsmith._load_main("album")
found = [name for name in sys.modules if name == "sweep" or name.startswith("ts_sweep_")]
pathlib.Path(sys.argv[2]).write_text(" ".join(found), encoding="utf-8", newline="\\n")
"""

#: Child runner that executes a script as `__main__` and writes stdout/stderr to files.
_EXEC_SCRIPT = """
import contextlib, io, pathlib, runpy, sys
script, out_file, err_file, *rest = sys.argv[1:]
sys.argv = [script, *rest]
out, err = io.StringIO(), io.StringIO()
code = 0
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else (1 if stop.code else 0)
pathlib.Path(out_file).write_text(out.getvalue(), encoding="utf-8", newline="\\n")
pathlib.Path(err_file).write_text(err.getvalue(), encoding="utf-8", newline="\\n")
raise SystemExit(code)
"""


def _words(text: str) -> str:
    """Collapse every whitespace run in *text* to a single space."""
    return " ".join(text.split())


def _run_script(script: Path, *args: str) -> tuple[int, str, str]:
    """Run *script* in a fresh Python process, capturing stdout/stderr to files."""
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "stdout.txt"
        err_path = Path(tmp) / "stderr.txt"
        done = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                _EXEC_SCRIPT,
                str(script),
                str(out_path),
                str(err_path),
                *args,
            ],
            timeout=_SUBPROCESS_TIMEOUT_S,
            check=False,
        )
        return (
            done.returncode,
            out_path.read_text(encoding="utf-8"),
            err_path.read_text(encoding="utf-8"),
        )


class DispatchTests(unittest.TestCase):
    """The dispatcher forwards arguments to the selected sub-tool and returns its code."""

    def test_arguments_and_exit_code_pass_through(self) -> None:
        seen: list[tuple[list[str], str | None]] = []

        def fake_main(
            argv: Sequence[str] | None = None, *, prog: str | None = None
        ) -> int:
            seen.append((list(argv or ()), prog))
            return 3

        with mock.patch.object(tagsmith, "_load_main", return_value=fake_main):
            code = tagsmith.main(["album", "--album", "x", "--mode", "scan"])
        self.assertEqual(code, 3)
        self.assertEqual(
            seen,
            [(["--album", "x", "--mode", "scan"], f"{tagsmith._parser().prog} album")],
        )

    def test_subcommand_help_reaches_tool_not_dispatcher(self) -> None:
        seen: list[list[str]] = []

        def fake_main(
            argv: Sequence[str] | None = None, *, prog: str | None = None
        ) -> int:
            seen.append(list(argv or ()))
            return 0

        with mock.patch.object(tagsmith, "_load_main", return_value=fake_main):
            self.assertEqual(tagsmith.main(["sweep", "--help", "--version"]), 0)
        self.assertEqual(seen, [["--help", "--version"]])

    def test_no_argv_reads_sys_argv(self) -> None:
        loaded: list[str] = []

        def fake_load(command: str) -> tagsmith.ToolMain:
            loaded.append(command)
            return lambda argv=None, *, prog=None: 0

        with (
            mock.patch.object(sys, "argv", ["tagsmith.py", "sweep", "--mode", "scan"]),
            mock.patch.object(tagsmith, "_load_main", side_effect=fake_load),
        ):
            self.assertEqual(tagsmith.main(), 0)
        self.assertEqual(loaded, ["sweep"])

    def test_unknown_command_exits_2_listing_commands(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            tagsmith.main(["unknown"])
        self.assertEqual(stop.exception.code, 2)
        for name in tagsmith.COMMANDS:
            self.assertIn(name, err.getvalue())

    def test_missing_command_leading_option_or_shared_library_error_exits_2(
        self,
    ) -> None:
        failure = tagsmith_project.SharedLibraryError("not here")
        for argv in ([], ["--mode", "scan"], ["sweep"]):
            with (
                mock.patch.object(tagsmith, "_load_main", side_effect=failure),
                contextlib.redirect_stderr(io.StringIO()) as err,
                self.assertRaises(SystemExit) as stop,
            ):
                tagsmith.main(argv)
            with self.subTest(argv=argv):
                self.assertEqual(stop.exception.code, 2)
                said = err.getvalue()
                loaded = argv == ["sweep"]
                self.assertEqual("SharedLibraryError: not here" in said, loaded, said)
                self.assertEqual("usage:" in said, not loaded, said)

    def test_version_prints_project_version(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            tagsmith.main(["--version"])
        self.assertEqual(stop.exception.code, 0)
        version = tagsmith_project.project_version()
        self.assertNotEqual(version, tagsmith_project.UNKNOWN_VERSION)
        self.assertIn(version, out.getvalue())

    def test_dispatcher_prog_follows_argv0_and_epilog_lists_prerequisites(self) -> None:
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["/somewhere/renamed.py", "--help"]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as stop,
        ):
            tagsmith.main()
        self.assertEqual(stop.exception.code, 0)
        text = out.getvalue()
        self.assertTrue(text.startswith("usage: renamed.py "), text)
        self.assertIn("Run `renamed.py COMMAND --help`", _words(text))
        self.assertIn("Prerequisites:", text)
        for name in tagsmith.COMMANDS:
            self.assertIn(name, text)


class LoadTests(unittest.TestCase):
    """`_load_main` imports the requested sub-tool lazily and without path duplication."""

    def test_each_command_loads_its_tools_main(self) -> None:
        for name, module in tagsmith.COMMANDS.items():
            with self.subTest(command=name):
                loaded = tagsmith._load_main(name)
                self.assertIs(sys.modules[module].main, loaded)

    def test_second_load_does_not_duplicate_sys_path_entry(self) -> None:
        folder = str(_HERE / tagsmith.COMMANDS["album"])
        tagsmith._load_main("album")
        tagsmith._load_main("album")
        self.assertEqual(sys.path.count(folder), 1)

    def test_shadowed_subtool_exits_2_before_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            decoy_file = Path(tmp) / "album.py"
            decoy_file.write_text("", encoding="utf-8", newline="\n")
            decoy = type(sys)("album")
            decoy.__file__ = str(decoy_file)
            err = io.StringIO()
            with (
                mock.patch.dict(sys.modules, {"album": decoy}),
                contextlib.redirect_stderr(err),
                self.assertRaises(SystemExit) as stop,
            ):
                tagsmith._load_main("album")
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("'album'", err.getvalue())

    def test_loading_album_does_not_import_sweep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "loaded.txt"
            done = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-I",
                    "-c",
                    _ALBUM_ONLY_CHILD,
                    str(_HERE),
                    str(report),
                ],
                timeout=_SUBPROCESS_TIMEOUT_S,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                check=False,
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual(report.read_text(encoding="utf-8").split(), [])


class HelpAndSmokeTests(unittest.TestCase):
    """Live subprocess checks for `--help` parity and sub-tool dispatch."""

    def test_each_commands_help_matches_standalone_tool(self) -> None:
        for name in tagsmith.COMMANDS:
            with self.subTest(command=name):
                via_rc, via_out, via_err = _run_script(
                    _HERE / "tagsmith.py", name, "--help"
                )
                module = tagsmith.COMMANDS[name]
                alone_rc, alone_out, alone_err = _run_script(
                    _HERE / module / f"{module}.py", "--help"
                )
                self.assertEqual(via_rc, 0, via_err)
                self.assertEqual(alone_rc, 0, alone_err)
                self.assertIn(f"usage: tagsmith.py {name}", via_out)
                self.assertEqual(
                    _words(
                        via_out.replace(
                            f"usage: tagsmith.py {name}", "usage: <prog>", 1
                        )
                    ),
                    _words(
                        alone_out.replace(f"usage: {module}.py", "usage: <prog>", 1)
                    ),
                )

    def test_art_scan_dispatch_runs_on_a_synthetic_album(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Bad Art Album"
            built, _out, built_err = _run_script(
                _HERE / "art" / "samples" / "build_bad_art_album.py",
                "--output",
                str(album),
            )
            self.assertEqual(built, 0, built_err)
            # An explicit rules file keeps the run off any user config.
            rules = Path(tmp) / "rules.toml"
            rules.write_text("[art]\nmin_px = 1000\n", encoding="utf-8", newline="\n")
            home = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "config")}
            with mock.patch.dict(os.environ, home):
                code, stdout, stderr = _run_script(
                    _HERE / "tagsmith.py",
                    "art",
                    "--album",
                    str(album),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules),
                    "--json",
                )
        self.assertEqual(code, 0, stderr)
        self.assertIn('"not_square"', stdout)

    def test_art_sweep_scan_dispatch_runs_on_a_synthetic_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "Music"
            built, _out, built_err = _run_script(
                _HERE / "art" / "samples" / "build_bad_art_album.py",
                "--output",
                str(library / "Example Band" / "Bad Art Album"),
            )
            self.assertEqual(built, 0, built_err)
            # An explicit rules file keeps the run off any user config.
            rules = Path(tmp) / "rules.toml"
            rules.write_text("[art]\nmin_px = 1000\n", encoding="utf-8", newline="\n")
            home = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "config")}
            with mock.patch.dict(os.environ, home):
                code, stdout, stderr = _run_script(
                    _HERE / "tagsmith.py",
                    "art-sweep",
                    "--library",
                    str(library),
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules),
                    "--json",
                )
        self.assertEqual(code, 0, stderr)
        self.assertIn('"not_square"', stdout)

    def test_sweep_scan_dispatch_runs_on_empty_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp) / "rules.toml"
            rules.write_text("schema = 1\n", encoding="utf-8", newline="\n")
            home = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "config")}
            with mock.patch.dict(os.environ, home):
                code, stdout, stderr = _run_script(
                    _HERE / "tagsmith.py",
                    "sweep",
                    "--library",
                    tmp,
                    "--mode",
                    "scan",
                    "--rules",
                    str(rules),
                    "--json",
                )
        self.assertEqual(code, 0, stderr)
        self.assertIn('"albums_scanned": 0', stdout)

    def test_health_scan_dispatch_runs_on_empty_library(self) -> None:
        self.assertIn("health", tagsmith.COMMANDS)
        with tempfile.TemporaryDirectory() as tmp:
            rules = Path(tmp) / "rules.toml"
            rules.write_text("schema = 1\n", encoding="utf-8", newline="\n")
            home = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "config")}
            with mock.patch.dict(os.environ, home):
                code, stdout, stderr = _run_script(
                    _HERE / "tagsmith.py",
                    "health",
                    "--library",
                    tmp,
                    "--mode",
                    "scan",
                    "--check",
                    "genres",
                    "--rules",
                    str(rules),
                    "--json",
                )
        self.assertEqual(code, 0, stderr)
        self.assertIn('"albums": 0', stdout)

    def test_identify_and_identify_sweep_dispatch_smoke(self) -> None:
        self.assertIn("identify", tagsmith.COMMANDS)
        self.assertIn("identify-sweep", tagsmith.COMMANDS)
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "Artist" / "Album"
            built, _out, built_err = _run_script(
                _HERE / "art" / "samples" / "build_bad_art_album.py",
                "--output",
                str(album),
            )
            self.assertEqual(built, 0, built_err)
            home = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "config")}
            with mock.patch.dict(os.environ, home):
                id_code, id_out, id_err = _run_script(
                    _HERE / "tagsmith.py",
                    "identify",
                    "--album",
                    str(album),
                    "--mode",
                    "scan",
                    "--json",
                )
                self.assertEqual(id_code, 0, id_err)
                self.assertIn('"mode": "scan"', id_out)

                sw_code, sw_out, sw_err = _run_script(
                    _HERE / "tagsmith.py",
                    "identify-sweep",
                    "--library",
                    tmp,
                    "--mode",
                    "scan",
                    "--json",
                )
                self.assertEqual(sw_code, 0, sw_err)
                self.assertIn('"albums_scanned": 1', sw_out)


if __name__ == "__main__":  # pragma: no cover - test suite entry point
    unittest.main()
