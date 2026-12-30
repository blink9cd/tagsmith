"""The tagsmith manifest reader: its version, and the shared libraries it locates.

Every case reads an invented ``pyproject.toml`` in a scratch folder beside invented
library folders, except those verifying this project's own manifest defaults.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import sys
import tempfile
import tomllib
import types
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path += [] if str(_HERE) in sys.path else [str(_HERE)]

import tagsmith_project as tp  # noqa: E402 - import follows the sys.path bootstrap above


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


class ScratchCase(unittest.TestCase):
    """A scratch folder holding the stand-in pyproject.toml and library folders."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.top = Path(scratch.name).resolve()
        self.project = self.top / "project"
        self.project.mkdir()
        self.config = self.project / "pyproject.toml"

    def write_config(self, text: str) -> None:
        """Write *text* to the stand-in pyproject.toml."""
        self.config.write_text(text, encoding="utf-8", newline="\n")

    def name_libraries(self, entries: Sequence[str]) -> None:
        """Write a pyproject.toml whose shared_libraries list is *entries*."""
        listed = ", ".join(f'"{entry}"' for entry in entries)
        self.write_config(f"[tool.tagsmith]\nshared_libraries = [{listed}]\n")

    def make_library(self, folder: Path) -> Path:
        """Create a library folder holding its own same-named module; return the folder."""
        folder.mkdir(parents=True)
        (folder / f"{folder.name}.py").write_text("", encoding="utf-8", newline="\n")
        return folder


class VersionTest(ScratchCase):
    """The version is the pyproject's, and 'unknown' whenever it cannot be read."""

    def test_the_project_files_version(self) -> None:
        self.write_config('[project]\nversion = "9.8.7"\n')
        self.assertEqual(tp.project_version(self.config), "9.8.7")

    def test_accepts_project_root_directory(self) -> None:
        self.write_config('[project]\nversion = "1.2.3"\n')
        self.assertEqual(tp.project_version(self.project), "1.2.3")

    def test_a_missing_file_is_unknown(self) -> None:
        self.assertEqual(tp.project_version(self.config), tp.UNKNOWN_VERSION)

    def test_a_malformed_file_is_unknown(self) -> None:
        self.write_config("[project\n")
        self.assertEqual(tp.project_version(self.config), "unknown")

    def test_a_version_that_is_not_text_is_unknown(self) -> None:
        self.write_config("[project]\nversion = 1\n")
        self.assertEqual(tp.project_version(self.config), "unknown")

    def test_a_project_that_is_not_a_table_is_unknown(self) -> None:
        self.write_config('project = "x"\n')
        self.assertEqual(tp.project_version(self.config), "unknown")

    def test_a_file_that_is_not_utf8_is_unknown(self) -> None:
        self.config.write_bytes(b'[project]\nversion = "\xff"\n')
        self.assertEqual(tp.project_version(self.config), "unknown")

    def test_the_default_is_this_projects_own_file(self) -> None:
        with tp.PROJECT_CONFIG.open("rb") as stream:
            declared = tomllib.load(stream)["project"]["version"]
        self.assertEqual(tp.project_version(), declared)


class SharedHelpersTest(unittest.TestCase):
    """Importing the reader is all a tool needs to import the shared helpers."""

    def test_the_helper_folder_is_on_the_path_once(self) -> None:
        self.assertEqual(tp.SRC_DIR, _HERE / "src")
        self.assertEqual(sys.path.count(str(tp.SRC_DIR)), 1)


class LocateTest(ScratchCase):
    """Each named folder, relative to the pyproject.toml, or an error naming it."""

    def test_each_folder_is_resolved_relative_to_the_config_in_order(self) -> None:
        second = self.make_library(self.top / "shared" / "second")
        first = self.make_library(self.project / "first")
        self.name_libraries(["first", "../shared/second"])
        self.assertEqual(tp.shared_library_folders(self.config), (first, second))

    def test_accepts_project_root_directory(self) -> None:
        first = self.make_library(self.project / "first")
        self.name_libraries(["first"])
        self.assertEqual(tp.shared_library_folders(self.project), (first,))

    def test_the_folders_are_read_relative_to_the_config_not_the_cwd(self) -> None:
        library = self.make_library(self.project / "one")
        self.name_libraries(["one"])
        elsewhere = self.top / "elsewhere"
        self.make_library(elsewhere / "one")
        before = Path.cwd()
        os.chdir(elsewhere)
        self.addCleanup(os.chdir, before)
        self.assertEqual(tp.shared_library_folders(self.config), (library,))

    def test_a_missing_folder_fails_naming_it_and_the_key(self) -> None:
        self.make_library(self.project / "present")
        self.name_libraries(["present", "absent"])
        with self.assertRaises(tp.SharedLibraryError) as caught:
            tp.shared_library_folders(self.config)
        message = str(caught.exception)
        self.assertIn("'absent'", message)
        self.assertIn("absent.py", message)
        self.assertIn(tp.CONFIG_KEY, message)
        self.assertIn(str(self.config), message)

    def test_a_folder_without_its_module_is_missing(self) -> None:
        (self.project / "hollow").mkdir()
        self.name_libraries(["hollow"])
        with self.assertRaisesRegex(tp.SharedLibraryError, "'hollow'.*hollow.py"):
            tp.shared_library_folders(self.config)

    def test_the_error_is_an_import_error(self) -> None:
        self.assertTrue(issubclass(tp.SharedLibraryError, ImportError))

    def test_a_same_named_folder_above_the_project_is_never_found(self) -> None:
        self.make_library(self.top / "decoy")
        self.name_libraries(["decoy"])
        with self.assertRaisesRegex(tp.SharedLibraryError, "'decoy'"):
            tp.shared_library_folders(self.config)

    def test_an_empty_list_names_nothing(self) -> None:
        self.name_libraries([])
        self.assertEqual(tp.shared_library_folders(self.config), ())

    def test_the_default_config_is_this_projects_own(self) -> None:
        folders = tp.shared_library_folders()
        self.assertEqual(folders, tp.shared_library_folders(tp.PROJECT_CONFIG))
        self.assertEqual(tp.PROJECT_CONFIG, _HERE.parent / "pyproject.toml")
        self.assertEqual(
            [folder.name for folder in folders],
            [
                "album_kit",
                "run_lock",
                "library_walk",
                "stdio_utf8",
                "bounded_fetch",
                "bounded_run",
                "identify_kit",
                "cover_art",
                "help_formatter",
                "dock_kit",
                "atomic_write",
                "os_schedule_gen",
                "launchd_agent",
                "inkscape_locate",
                "swift_gate",
                "pyproject_config",
                "venv_prune",
                "nested_checkout",
                "signed_app",
            ],
        )


class ShapeTest(ScratchCase):
    """A manifest that is unreadable or misshapen fails, naming the key and the file."""

    def assert_refused(self, text: str, fragment: str) -> None:
        """Assert locating under *text* fails with *fragment* in the message."""
        self.write_config(text)
        with self.assertRaises(tp.SharedLibraryError) as caught:
            tp.shared_library_folders(self.config)
        self.assertIn(fragment, str(caught.exception))
        self.assertIn(tp.CONFIG_KEY, str(caught.exception))
        self.assertIn(str(self.config), str(caught.exception))

    def test_a_missing_config_fails(self) -> None:
        with self.assertRaisesRegex(tp.SharedLibraryError, "cannot read"):
            tp.shared_library_folders(self.config)

    def test_a_malformed_config_fails(self) -> None:
        self.assert_refused("[tool.tagsmith\n", "cannot read")

    def test_a_config_that_is_not_utf8_fails(self) -> None:
        self.config.write_bytes(b'[tool.tagsmith]\nshared_libraries = ["\xff"]\n')
        with self.assertRaisesRegex(tp.SharedLibraryError, "cannot read"):
            tp.shared_library_folders(self.config)

    def test_no_key_fails(self) -> None:
        for text in (
            "",
            'tool = "x"\n',
            '[tool]\ntagsmith = "x"\n',
            "[tool.tagsmith]\n",
        ):
            with self.subTest(text=text):
                self.assert_refused(text, "names no")

    def test_a_key_that_is_not_a_list_fails(self) -> None:
        self.assert_refused('[tool.tagsmith]\nshared_libraries = "one"\n', "names no")

    def test_an_entry_that_is_not_text_fails(self) -> None:
        self.assert_refused(
            "[tool.tagsmith]\nshared_libraries = [1]\n", "1 is not a folder path"
        )

    def test_an_empty_entry_fails(self) -> None:
        for entry in ("", "  "):
            with self.subTest(entry=entry):
                self.assert_refused(
                    f'[tool.tagsmith]\nshared_libraries = ["{entry}"]\n',
                    "is not a folder path",
                )

    def test_an_absolute_entry_fails(self) -> None:
        library = self.make_library(self.project / "real")
        for entry in (library.as_posix(), "/x", "C:/x", "C:x", "//server/share/x"):
            with self.subTest(entry=entry):
                self.assert_refused(
                    f"[tool.tagsmith]\nshared_libraries = ['{entry}']\n",
                    "is absolute",
                )

    def test_nothing_is_added_when_any_entry_fails(self) -> None:
        self.make_library(self.project / "good")
        self.name_libraries(["good", "absent"])
        search: list[str] = []
        with self.assertRaises(tp.SharedLibraryError):
            tp.add_shared_libraries(self.config, search)
        self.assertEqual(search, [])


class AddTest(ScratchCase):
    """The folders go on the search path once each, after what is there."""

    def test_each_folder_is_appended_once(self) -> None:
        one = self.make_library(self.project / "one")
        two = self.make_library(self.project / "two")
        self.name_libraries(["one", "two", "one"])
        search = ["first", str(two)]
        self.assertEqual(tp.add_shared_libraries(self.config, search), (one, two, one))
        self.assertEqual(search, ["first", str(two), str(one)])
        tp.add_shared_libraries(self.config, search)
        self.assertEqual(search, ["first", str(two), str(one)])

    def test_the_default_search_path_is_sys_path(self) -> None:
        self.make_library(self.project / "solo")
        self.name_libraries(["solo"])
        before = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), before)
        (folder,) = tp.add_shared_libraries(self.config)
        self.assertEqual(sys.path, [*before, str(folder)])

    def test_accepts_project_root_directory(self) -> None:
        one = self.make_library(self.project / "one")
        self.name_libraries(["one"])
        search: list[str] = []
        self.assertEqual(tp.add_shared_libraries(self.project, search), (one,))
        self.assertEqual(search, [str(one)])


class OriginCase(ScratchCase):
    """A library ``alpha`` in its named folder, and a decoy of it in another folder."""

    def setUp(self) -> None:
        super().setUp()
        self.folder = self.make_library(self.project / "alpha")
        self.name_libraries(["alpha"])
        self.decoys = self.top / "decoys"
        self.decoys.mkdir()
        self.decoy = self.decoys / "alpha.py"
        self.decoy.write_text("", encoding="utf-8", newline="\n")
        importlib.invalidate_caches()


class OriginTest(OriginCase):
    """Each library must load from its named folder, checked before any is imported."""

    def test_a_same_named_module_earlier_on_the_path_fails_by_name(self) -> None:
        with self.assertRaises(tp.SharedLibraryError) as caught:
            tp.add_shared_libraries(self.config, [str(self.decoys)])
        message = str(caught.exception)
        self.assertIn("'alpha'", message)
        self.assertIn(str(self.decoy), message)
        self.assertIn(str(self.folder), message)
        self.assertIn(tp.CONFIG_KEY, message)
        self.assertIn(str(self.config), message)

    def test_a_module_already_loaded_from_elsewhere_fails_by_name(self) -> None:
        loaded = types.ModuleType("alpha")
        loaded.__file__ = str(self.decoy)
        with (
            mock.patch.dict(sys.modules, {"alpha": loaded}),
            self.assertRaises(tp.SharedLibraryError) as caught,
        ):
            tp.add_shared_libraries(self.config, [])
        self.assertIn(str(self.decoy), str(caught.exception))

    def test_a_module_already_loaded_with_no_file_fails_naming_it_so(self) -> None:
        with (
            mock.patch.dict(sys.modules, {"alpha": types.ModuleType("alpha")}),
            self.assertRaises(tp.SharedLibraryError) as caught,
        ):
            tp.add_shared_libraries(self.config, [])
        self.assertIn("'alpha'", str(caught.exception))
        self.assertIn("built-in or namespace", str(caught.exception))

    def test_a_module_already_loaded_from_its_folder_passes(self) -> None:
        loaded = types.ModuleType("alpha")
        loaded.__file__ = str(self.folder / "alpha.py")
        with mock.patch.dict(sys.modules, {"alpha": loaded}):
            self.assertEqual(tp.add_shared_libraries(self.config, []), (self.folder,))

    def test_the_folder_alone_on_the_path_passes(self) -> None:
        search = ["elsewhere"]
        self.assertEqual(tp.add_shared_libraries(self.config, search), (self.folder,))

    def test_a_module_file_linked_to_a_file_elsewhere_passes(self) -> None:
        module = self.folder / "alpha.py"
        module.unlink()
        _symlink_or_skip(self, module, self.decoy)
        search = [str(self.folder)]
        self.assertEqual(tp.add_shared_libraries(self.config, search), (self.folder,))

    def test_the_default_search_path_is_checked_too(self) -> None:
        before = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), before)
        sys.path.insert(0, str(self.decoys))
        with self.assertRaisesRegex(tp.SharedLibraryError, "'alpha'"):
            tp.add_shared_libraries(self.config)

    def test_the_check_imports_no_library(self) -> None:
        with self.assertRaises(tp.SharedLibraryError):
            tp.add_shared_libraries(self.config, [str(self.decoys)])
        self.assertNotIn("alpha", sys.modules)

    def test_origin_error_does_not_mutate_search_path(self) -> None:
        search = [str(self.decoys)]
        with self.assertRaises(tp.SharedLibraryError):
            tp.add_shared_libraries(self.config, search)
        self.assertEqual(search, [str(self.decoys)])

    def test_symlinked_library_folder_checks_entry_module_name(self) -> None:
        target = self.top / "real_target"
        target.mkdir()
        (target / "alias_lib.py").write_text("", encoding="utf-8", newline="\n")
        link = self.project / "alias_lib"
        _symlink_or_skip(self, link, target, target_is_directory=True)
        self.name_libraries(["alias_lib"])
        search: list[str] = []
        self.assertEqual(
            tp.add_shared_libraries(self.config, search), (target.resolve(),)
        )
        self.assertEqual(search, [str(target.resolve())])

    def test_shadowed_ts_changes_on_sys_path_fails_and_rolls_back(self) -> None:
        ts_decoys = self.top / "ts_decoys"
        ts_decoys.mkdir()
        (ts_decoys / "ts_changes.py").write_text("", encoding="utf-8", newline="\n")
        before = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), before)
        sys.path.insert(0, str(ts_decoys))
        expected = list(sys.path)
        with (
            mock.patch.dict(sys.modules, {}, clear=False),
            self.assertRaisesRegex(tp.SharedLibraryError, "'ts_changes'"),
        ):
            sys.modules.pop("ts_changes", None)
            tp.add_shared_libraries(self.config)
        self.assertEqual(sys.path, expected)


class ExitTest(OriginCase):
    """An entry file run as a script exits 2 with the error, never a traceback."""

    def run_exiting(self, search: list[str]) -> tuple[object, str]:
        """Return the exit code and stderr of a failing call with exit_on_failure."""
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["/somewhere/tool.py"]),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as stop,
        ):
            tp.add_shared_libraries(self.config, search, exit_on_failure=True)
        return stop.exception.code, err.getvalue()

    def test_a_failure_exits_2_naming_the_script_and_the_error(self) -> None:
        code, err = self.run_exiting([str(self.decoys)])
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("tool.py: SharedLibraryError: "), err)
        self.assertIn("'alpha'", err)
        self.assertEqual(err.count("\n"), 1)

    def test_a_control_character_in_the_error_is_escaped(self) -> None:
        self.name_libraries(["missing\\u001b"])
        code, err = self.run_exiting([])
        self.assertEqual(code, 2)
        self.assertNotIn("\x1b", err)
        self.assertIn("\\x1b", err)

    def test_without_it_the_error_is_raised(self) -> None:
        with self.assertRaises(tp.SharedLibraryError):
            tp.add_shared_libraries(self.config, [str(self.decoys)])


class SiblingTest(OriginCase):
    """A sibling tool's module loads from its own folder, or fails by name."""

    def test_a_sibling_found_in_its_folder_passes(self) -> None:
        tp.confirm_from("alpha", self.folder, search_path=[str(self.folder)])

    def test_a_sibling_shadowed_earlier_on_the_path_fails_by_name(self) -> None:
        search = [str(self.decoys), str(self.folder)]
        with self.assertRaises(tp.SharedLibraryError) as caught:
            tp.confirm_from("alpha", self.folder, search_path=search)
        message = str(caught.exception)
        self.assertIn("'alpha'", message)
        self.assertIn(str(self.decoy), message)
        self.assertIn(str(self.folder), message)

    def test_a_shadowed_sibling_exits_2_when_asked(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["sweep.py"]),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as stop,
        ):
            tp.confirm_from(
                "alpha",
                self.folder,
                search_path=[str(self.decoys)],
                exit_on_failure=True,
            )
        self.assertEqual(stop.exception.code, 2)
        self.assertTrue(err.getvalue().startswith("sweep.py: SharedLibraryError: "))


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """unittest's hook: run this module's own tests plus every suite under tests/."""
    suite_dir = str(_HERE / "tests")
    grouped = loader.discover(suite_dir, top_level_dir=suite_dir)
    return unittest.TestSuite([tests, grouped])


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
