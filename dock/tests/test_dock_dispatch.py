"""Unit tests for ``dock.py`` routing and ``td_dispatch`` item/global actions."""

from __future__ import annotations

import io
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

import dock_case  # noqa: E402, F401 - puts dock and shared libraries on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
import library_walk  # noqa: E402 - on sys.path through dock_case
import td_dispatch  # noqa: E402 - dock/src inserted above


class DockEntryRoutingTest(unittest.TestCase):
    """``dock.main`` routes ``--dispatch`` to ``td_dispatch`` and all else to ``dock_kit``."""

    def test_non_dispatch_routes_to_kit_main(self) -> None:
        calls: list[tuple[list[str], Path, Path]] = []

        def fake_kit(
            argv: list[str], *, manifest: Path, entry: Path, albums: object
        ) -> int:
            self.assertIs(albums, library_walk.dropped_albums)
            calls.append((argv, manifest, entry))
            return 0

        code = dock.main(["--mode", "status"], kit_main=fake_kit)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0], ["--mode", "status"])
        # --dispatch after another flag is NOT treated as a dispatch invocation.
        calls.clear()
        code2 = dock.main(["--mode", "status", "--dispatch"], kit_main=fake_kit)
        self.assertEqual(code2, 0)
        self.assertEqual(calls[0][0], ["--mode", "status", "--dispatch"])

    def test_dispatch_routes_to_td_dispatch(self) -> None:
        seen: list[list[str]] = []

        def record_argv(argv: list[str]) -> int:
            seen.append(argv)
            return 0

        code = dock.main(
            ["--dispatch", "run", "--item", "/Music/Artist/Album"],
            runner=record_argv,
        )
        self.assertEqual(code, 0)
        self.assertIn("fix", seen[0])


class DispatchItemAndGlobalTest(unittest.TestCase):
    """Verify argv construction, auto-tag-refresh, and global sweep/edit-rules."""

    def test_item_argv_for_every_item_mode(self) -> None:
        album = Path("/Music/Artist/Album")
        for mode in td_dispatch.TEMPLATE_ITEM_MODES:
            with self.subTest(mode=mode):
                argv = td_dispatch.item_argv(mode, album, python="py")
                self.assertEqual(argv[0], "py")
                self.assertTrue(argv[1].endswith("tagsmith.py"))
                self.assertIn("--album", argv)
                self.assertIn(str(album), argv)
                self.assertIn("--progress-lines", argv)
        with self.assertRaises(ValueError):
            td_dispatch.item_argv("sweep", album)

    def test_item_dispatch_with_auto_tag_refresh_passes_changed_list(self) -> None:
        seen_argv: list[list[str]] = []
        refreshed: list[Path] = []

        def fake_runner(argv: list[str]) -> int:
            seen_argv.append(argv)
            idx = argv.index("--changed-list")
            atomic_write.replace_text(
                Path(argv[idx + 1]), "/Music/Artist/Album/01.mp3\n"
            )
            return 0

        def record_refresh(path: Path) -> int:
            refreshed.append(path)
            return 0

        code = td_dispatch.main(
            [
                "--dispatch",
                "run",
                "--item",
                "/Music/Artist/Album",
                "--auto-tag-refresh",
            ],
            runner=fake_runner,
            refresh_fn=record_refresh,
        )
        self.assertEqual(code, 0)
        self.assertIn("--changed-list", seen_argv[0])
        self.assertEqual(len(refreshed), 1)

    def test_global_sweep_passes_library_and_optional_auto_tag_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            seen: list[list[str]] = []
            refreshed: list[Path] = []

            def record_argv(argv: list[str]) -> int:
                seen.append(argv)
                return 0

            def record_refresh(path: Path) -> int:
                refreshed.append(path)
                return 0

            code = td_dispatch.main(
                ["--dispatch", "sweep", "--library", str(lib), "--auto-tag-refresh"],
                runner=record_argv,
                refresh_fn=record_refresh,
            )
            self.assertEqual(code, 0)
            self.assertIn("sweep", seen[0])
            self.assertIn("--mode", seen[0])
            self.assertIn("apply", seen[0])
            self.assertIn(str(lib), seen[0])
            self.assertIn("--changed-list", seen[0])
            self.assertEqual(len(refreshed), 1)

    def test_global_sweep_without_auto_refresh_omits_changed_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            seen: list[list[str]] = []

            def record_argv(argv: list[str]) -> int:
                seen.append(argv)
                return 0

            with mock.patch.dict(
                "os.environ", {"XDG_CONFIG_HOME": str(lib)}, clear=False
            ):
                code = td_dispatch.main(
                    ["--dispatch", "sweep", "--library", str(lib)],
                    runner=record_argv,
                )
            self.assertEqual(code, 0)
            self.assertNotIn("--changed-list", seen[0])

    def test_global_sweep_defaults_library_to_home_music_albums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            seen: list[list[str]] = []

            def record_argv(argv: list[str]) -> int:
                seen.append(argv)
                return 0

            code = td_dispatch.main(
                ["--dispatch", "sweep"],
                runner=record_argv,
                environ={"HOME": str(home), "XDG_CONFIG_HOME": str(home / "xdg")},
            )
            self.assertEqual(code, 0)
            self.assertIn(str(home / "Music" / "Albums"), seen[0])

    def test_default_library_matches_library_walk(self) -> None:
        import library_walk

        self.assertEqual(
            td_dispatch._resolve_library(None, {"HOME": str(Path.home())}),
            Path(library_walk.DEFAULT_LIBRARY).expanduser(),
        )

    def test_dock_toml_auto_tag_refresh_enables_refresh_without_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg = root / "tagsmith" / "dock.toml"
            cfg.parent.mkdir(parents=True)
            atomic_write.replace_text(cfg, "[tag_refresh]\nauto = true\n")
            seen: list[list[str]] = []
            refreshed: list[Path] = []

            def record_argv(argv: list[str]) -> int:
                seen.append(argv)
                return 0

            def record_refresh(path: Path) -> int:
                refreshed.append(path)
                return 0

            code = td_dispatch.main(
                ["--dispatch", "run", "--item", "/Music/Artist/Album"],
                runner=record_argv,
                refresh_fn=record_refresh,
                environ={"XDG_CONFIG_HOME": str(root)},
            )
            self.assertEqual(code, 0)
            self.assertIn("--changed-list", seen[0])
            self.assertEqual(len(refreshed), 1)

    def test_edit_rules_config_error_returns_exit_2(self) -> None:
        from ts_errors import ConfigError

        def fail_editor(
            *, rules_path: Path | None = None, environ: object = None
        ) -> int:
            del environ
            raise ConfigError(f"bad rules path: {rules_path}")

        err_buf = io.StringIO()
        with mock.patch("sys.stderr", err_buf):
            code = td_dispatch.main(
                ["--dispatch", "edit-rules"],
                editor_fn=fail_editor,
            )
        self.assertEqual(code, 2)
        self.assertIn("bad rules path", err_buf.getvalue())

    def test_run_child_argv_forwards_sigint_gracefully_without_sigkill(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX process-group SIGINT")
        import os
        import signal
        import subprocess
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ready_file = root / "ready"
            caught_file = root / "caught"
            child_code = (
                "import signal, sys, time\n"
                "from pathlib import Path\n"
                f"ready = Path({str(ready_file)!r})\n"
                f"caught = Path({str(caught_file)!r})\n"
                "def on_int(_s, _f):\n"
                "    caught.write_text('graceful', encoding='utf-8')\n"
                "    sys.exit(130)\n"
                "signal.signal(signal.SIGINT, on_int)\n"
                "ready.write_text('ok', encoding='utf-8')\n"
                "for _ in range(200):\n"
                "    time.sleep(0.05)\n"
            )
            wrapper = (
                "import sys\n"
                f"sys.path.insert(0, {str(_DOCK_DIR)!r})\n"
                f"sys.path.insert(0, {str(_SRC_DIR)!r})\n"
                "import dock, td_dispatch\n"
                f"code = td_dispatch._run_child_argv([sys.executable, '-I', '-c', {child_code!r}], timeout_s=10.0)\n"
                "sys.exit(code)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", wrapper],
                start_new_session=True,
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not ready_file.is_file():
                time.sleep(0.02)
            self.assertTrue(ready_file.is_file(), "child never became ready")
            os.killpg(proc.pid, signal.SIGINT)
            rc = proc.wait(timeout=5.0)
            self.assertEqual(rc, 130)
            self.assertEqual(caught_file.read_text(encoding="utf-8"), "graceful")

    def test_global_edit_rules_invokes_rules_editor(self) -> None:
        called: list[Path | None] = []

        def fake_editor(
            *, rules_path: Path | None = None, environ: object = None
        ) -> int:
            del environ
            called.append(rules_path)
            return 0

        code = td_dispatch.main(
            ["--dispatch", "edit-rules"],
            editor_fn=fake_editor,
        )
        self.assertEqual(code, 0)
        self.assertEqual(called, [None])

    def test_missing_or_unexpected_item_returns_2(self) -> None:
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(td_dispatch.main(["--dispatch", "run"]), 2)
            self.assertEqual(
                td_dispatch.main(["--dispatch", "sweep", "--item", "/tmp/a"]), 2
            )
            self.assertEqual(td_dispatch.main(["--unknown-flag"]), 2)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
