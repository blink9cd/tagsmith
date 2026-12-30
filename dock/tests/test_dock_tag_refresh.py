"""Unit tests for ``td_tag_refresh`` optional post-write Music.app refresh."""

from __future__ import annotations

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

import dock_case  # noqa: E402, F401 - puts dock and shared libraries on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
import td_tag_refresh  # noqa: E402 - dock/src inserted above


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


class TagRefreshConfigTest(unittest.TestCase):
    """Reading ``[tag_refresh]`` from ``dock.toml`` under XDG or HOME."""

    def test_default_config_path_honors_absolute_xdg_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            xdg_path = td_tag_refresh.default_config_path(
                {"XDG_CONFIG_HOME": str(base / "xdg"), "HOME": str(base / "home")}
            )
            self.assertEqual(xdg_path, base / "xdg" / "tagsmith" / "dock.toml")
            rel_path = td_tag_refresh.default_config_path(
                {"XDG_CONFIG_HOME": "relative/path", "HOME": str(base / "home")}
            )
            self.assertEqual(
                rel_path, base / "home" / ".config" / "tagsmith" / "dock.toml"
            )
            no_home = td_tag_refresh.default_config_path({})
            self.assertTrue(no_home.as_posix().endswith(".config/tagsmith/dock.toml"))

    def test_read_config_missing_invalid_or_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            env = {"XDG_CONFIG_HOME": str(base)}
            self.assertEqual(
                td_tag_refresh.read_tag_refresh_config(env),
                td_tag_refresh.TagRefreshConfig(),
            )
            cfg = base / "tagsmith" / "dock.toml"
            cfg.parent.mkdir(parents=True)
            # Symlink and oversized dock.toml are safely ignored.
            real_cfg = base / "real.toml"
            atomic_write.replace_text(real_cfg, "[tag_refresh]\nauto = true\n")
            _symlink_or_skip(self, cfg, real_cfg)
            self.assertEqual(
                td_tag_refresh.read_tag_refresh_config(env),
                td_tag_refresh.TagRefreshConfig(),
            )
            cfg.unlink()
            atomic_write.replace_text(
                cfg,
                "# " + ("x" * (td_tag_refresh.MAX_CONFIG_BYTES + 10)) + "\n",
            )
            self.assertEqual(
                td_tag_refresh.read_tag_refresh_config(env),
                td_tag_refresh.TagRefreshConfig(),
            )
            atomic_write.replace_text(cfg, "not = [valid toml")
            self.assertEqual(
                td_tag_refresh.read_tag_refresh_config(env),
                td_tag_refresh.TagRefreshConfig(),
            )
            atomic_write.replace_text(cfg, 'tag_refresh = "wrong"\n')
            self.assertEqual(
                td_tag_refresh.read_tag_refresh_config(env),
                td_tag_refresh.TagRefreshConfig(),
            )
            atomic_write.replace_text(
                cfg,
                '[tag_refresh]\nauto = true\nscript = "/tmp/tr.py"\n',
            )
            parsed = td_tag_refresh.read_tag_refresh_config(env)
            self.assertTrue(parsed.auto)
            self.assertEqual(parsed.script, Path("/tmp/tr.py"))
            self.assertTrue(td_tag_refresh.should_auto_refresh(False, parsed))
            self.assertTrue(
                td_tag_refresh.should_auto_refresh(
                    True, td_tag_refresh.TagRefreshConfig()
                )
            )
            self.assertFalse(
                td_tag_refresh.should_auto_refresh(
                    False, td_tag_refresh.TagRefreshConfig()
                )
            )


class TagRefreshDiscoveryAndRunTest(unittest.TestCase):
    """Locating and running ``tag_refresh`` on a changed-tracks list."""

    def test_find_tag_refresh_config_path_and_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            py_script = root / "tr.py"
            atomic_write.replace_text(py_script, "")
            bin_script = root / "tr_bin"
            atomic_write.replace_text(bin_script, "")
            self.assertEqual(
                td_tag_refresh.find_tag_refresh(py_script, python="py"),
                ["py", str(py_script)],
            )
            self.assertEqual(
                td_tag_refresh.find_tag_refresh(bin_script, python="py"),
                [str(bin_script)],
            )
            self.assertEqual(
                td_tag_refresh.find_tag_refresh(
                    None, which=lambda _name: "/usr/local/bin/tag_refresh"
                ),
                ["/usr/local/bin/tag_refresh"],
            )
            direct = root / "tag_refresh" / "tag_refresh.py"
            direct.parent.mkdir(parents=True)
            atomic_write.replace_text(direct, "")
            self.assertEqual(
                td_tag_refresh.find_tag_refresh(
                    None, python="py", which=lambda _name: None, search_root=root
                ),
                ["py", str(direct)],
            )

        with tempfile.TemporaryDirectory() as empty_tmp:
            empty = Path(empty_tmp).resolve()
            self.assertIsNone(
                td_tag_refresh.find_tag_refresh(
                    None,
                    python="py",
                    which=lambda _name: None,
                    search_root=empty,
                )
            )

    def test_run_tag_refresh_handles_missing_empty_unfound_ok_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            missing = root / "missing.txt"
            self.assertEqual(
                td_tag_refresh.run_tag_refresh(missing, command_prefix=["tr"]), 0
            )
            empty = root / "empty.txt"
            atomic_write.replace_text(empty, "\n  \n")
            self.assertEqual(
                td_tag_refresh.run_tag_refresh(empty, command_prefix=["tr"]), 0
            )
            changed = root / "changed.txt"
            atomic_write.replace_text(changed, "/music/01.mp3\n")
            notices: list[str] = []
            self.assertEqual(
                td_tag_refresh.run_tag_refresh(
                    changed, command_prefix=None, notice=notices.append
                ),
                0,
            )
            self.assertTrue(any("not found" in n for n in notices))

            seen: list[list[str]] = []

            def record_argv(argv: list[str]) -> int:
                seen.append(argv)
                return 0

            code = td_tag_refresh.run_tag_refresh(
                changed,
                command_prefix=["py", "tr.py"],
                runner=record_argv,
                notice=notices.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(seen, [["py", "tr.py", "--tracks-from", str(changed)]])

            fail_notices: list[str] = []
            fail_code = td_tag_refresh.run_tag_refresh(
                changed,
                command_prefix=["tr"],
                runner=lambda _argv: 7,
                notice=fail_notices.append,
            )
            self.assertEqual(fail_code, 7)
            self.assertTrue(any("exited with status 7" in n for n in fail_notices))
            self.assertFalse(any("(exit 7)" in n for n in fail_notices))

    def test_refresh_if_enabled_wires_config_and_runner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            script = root / "tr.py"
            atomic_write.replace_text(script, "")
            cfg = root / "tagsmith" / "dock.toml"
            cfg.parent.mkdir(parents=True)
            atomic_write.replace_text(
                cfg,
                f'[tag_refresh]\nauto = true\nscript = "{script.as_posix()}"\n',
            )
            changed = root / "changed.txt"
            atomic_write.replace_text(changed, "/music/01.mp3\n")
            ran: list[list[str]] = []

            def record_run(argv: list[str]) -> int:
                ran.append(argv)
                return 0

            code = td_tag_refresh.refresh_if_enabled(
                changed,
                environ={"XDG_CONFIG_HOME": str(root)},
                python="py",
                runner=record_run,
                notice=lambda _msg: None,
            )
            self.assertEqual(code, 0)
            self.assertEqual(ran, [["py", str(script), "--tracks-from", str(changed)]])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
