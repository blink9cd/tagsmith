"""Optional post-write ``tag_refresh`` integration for the tagsmith Dock dispatcher.

Reads the optional ``[tag_refresh]`` table from ``~/.config/tagsmith/dock.toml``
(honoring an absolute ``XDG_CONFIG_HOME``), combines it with the ``--auto-tag-refresh``
toggle from the Dock app's Settings window, discovers ``tag_refresh`` at runtime without
hardcoded machine paths, and invokes it with ``--tracks-from <changed-list>`` when any
track's tags or cover art were written or restored.

Entry point assumptions: pure helper module imported by ``td_dispatch`` (and importable
alone). Real subprocess execution lives behind an injectable runner.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_READER_DIR = str(Path(__file__).resolve().parents[2] / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=False)

import album_kit  # noqa: E402, F401 - puts album_kit/src on sys.path
import ak_files  # noqa: E402 - import follows bootstrap

#: Environment variable for the XDG configuration base directory.
_XDG_ENV_NAME: Final = "XDG_CONFIG_HOME"
_HOME_ENV_NAME: Final = "HOME"
_HOME_CONFIG_DIR: Final = ".config"
#: Relative config file location under the configuration base directory.
CONFIG_RELPATH: Final = Path("tagsmith") / "dock.toml"
#: The optional TOML table controlling automatic post-write tag refresh.
TAG_REFRESH_TABLE: Final = "tag_refresh"
#: Upper bound on ``dock.toml`` size so an unintended huge file is never read into memory.
MAX_CONFIG_BYTES: Final = 64 * 1024
#: Upper bound on ``--changed-list`` file size (16 MiB).
MAX_CHANGED_LIST_BYTES: Final = 16 * 1024 * 1024
#: Maximum seconds allowed for a single ``tag_refresh`` invocation.
TAG_REFRESH_TIMEOUT_S: Final = 300.0


@dataclass(frozen=True)
class TagRefreshConfig:
    """User configuration from ``[tag_refresh]`` in ``dock.toml``."""

    auto: bool = False
    script: Path | None = None


def default_config_path(environ: Mapping[str, str]) -> Path:
    """Return ``tagsmith/dock.toml`` under ``XDG_CONFIG_HOME`` or ``~/.config``."""
    xdg = environ.get(_XDG_ENV_NAME, "")
    if xdg and Path(xdg).is_absolute():
        return Path(xdg) / CONFIG_RELPATH
    home = environ.get(_HOME_ENV_NAME)
    base = Path(home) if home else Path.home()
    return base / _HOME_CONFIG_DIR / CONFIG_RELPATH


def read_tag_refresh_config(environ: Mapping[str, str]) -> TagRefreshConfig:
    """Read ``[tag_refresh]`` from ``dock.toml`` safely (nofollow, bounded); defaults on error."""
    path = default_config_path(environ)
    try:
        raw = ak_files.read_regular(path, MAX_CONFIG_BYTES + 1, follow=False)
    except OSError:
        return TagRefreshConfig()
    if len(raw) > MAX_CONFIG_BYTES:
        return TagRefreshConfig()
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return TagRefreshConfig()
    table = document.get(TAG_REFRESH_TABLE)
    if not isinstance(table, Mapping):
        return TagRefreshConfig()
    raw_auto = table.get("auto")
    auto = raw_auto if isinstance(raw_auto, bool) else False
    raw_script = table.get("script")
    script = (
        Path(raw_script.strip()).expanduser()
        if isinstance(raw_script, str) and raw_script.strip()
        else None
    )
    return TagRefreshConfig(auto=auto, script=script)


def should_auto_refresh(flag: bool, config: TagRefreshConfig) -> bool:
    """Whether post-write ``tag_refresh`` is enabled by CLI flag or config."""
    return flag or config.auto


def _script_command(path: Path, python: str) -> list[str]:
    """Return the argv prefix to invoke *path* as a Python script or executable."""
    if path.suffix.lower() == ".py":
        return [python, str(path)]
    return [str(path)]


#: Maximum ancestor folders walked when discovering a sibling ``tag_refresh`` tool.
_MAX_ANCESTOR_DEPTH: Final = 6


def _discover_sibling_script(search_root: Path) -> Path | None:
    """Search upward from *search_root* for a sibling ``tag_refresh/tag_refresh.py``."""
    ancestors = (search_root, *search_root.parents)[:_MAX_ANCESTOR_DEPTH]
    for ancestor in ancestors:
        direct = ancestor / "tag_refresh" / "tag_refresh.py"
        if direct.is_file():
            return direct
        if (ancestor / ".git").exists():
            break
    return None


def find_tag_refresh(
    config_script: Path | None,
    *,
    python: str = sys.executable,
    which: Callable[[str], str | None] = shutil.which,
    search_root: Path | None = None,
) -> list[str] | None:
    """Locate ``tag_refresh`` via config, ``PATH``, or sibling project discovery."""
    if config_script is not None and config_script.is_file():
        return _script_command(config_script, python)
    on_path = which("tag_refresh")
    if on_path:
        return [on_path]
    root = Path(__file__).resolve().parent if search_root is None else search_root
    sibling = _discover_sibling_script(root)
    if sibling is not None:
        return [python, str(sibling)]
    return None


def _run_subprocess(
    argv: list[str],
) -> int:  # pragma: no cover - live subprocess seam swapped in tests
    """Run *argv* via ``bounded_run``, forwarding output to stderr so Dock summaries stay intact."""
    import bounded_run

    try:
        done = bounded_run.run_bounded(argv, timeout=TAG_REFRESH_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError) as error:
        print(
            f"auto tag_refresh: failed to run tag_refresh ({type(error).__name__})",
            file=sys.stderr,
            flush=True,
        )
        return 1
    if done.stdout:
        print(done.stdout, end="", file=sys.stderr, flush=True)
    if done.stderr:
        print(done.stderr, end="", file=sys.stderr, flush=True)
    return done.returncode


def _default_notice(text: str) -> None:  # pragma: no cover - stderr writer seam
    """Write a single notice line to stderr."""
    print(text, file=sys.stderr, flush=True)


def run_tag_refresh(
    changed_list: Path,
    *,
    command_prefix: Sequence[str] | None,
    runner: Callable[[list[str]], int] = _run_subprocess,
    notice: Callable[[str], None] = _default_notice,
) -> int:
    """Run ``tag_refresh --tracks-from <changed_list>`` when *changed_list* has entries.

    Returns ``0`` when nothing changed or when ``tag_refresh`` is not installed (with a
    notice on stderr); otherwise returns ``tag_refresh``'s exit code.
    """
    try:
        raw = ak_files.read_regular(
            changed_list, MAX_CHANGED_LIST_BYTES + 1, follow=False
        )
    except FileNotFoundError:
        return 0
    except OSError as error:
        notice(f"auto tag_refresh: cannot read changed list ({type(error).__name__})")
        return 0
    if len(raw) > MAX_CHANGED_LIST_BYTES:
        notice("auto tag_refresh: changed list exceeds size limit; skipping")
        return 0
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        notice("auto tag_refresh: changed list is not valid UTF-8; skipping")
        return 0
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return 0
    if not command_prefix:
        notice("auto tag_refresh: tag_refresh not found; skipping")
        return 0
    argv = [*command_prefix, "--tracks-from", str(changed_list)]
    code = runner(argv)
    if code != 0:
        notice(f"auto tag_refresh: tag_refresh exited with status {code}")
    return code


def refresh_if_enabled(
    changed_list: Path,
    *,
    environ: Mapping[str, str] | None = None,
    python: str = sys.executable,
    runner: Callable[[list[str]], int] = _run_subprocess,
    notice: Callable[[str], None] = _default_notice,
) -> int:
    """Discover ``tag_refresh`` using *environ* config and run it on *changed_list*."""
    env = os.environ if environ is None else environ
    config = read_tag_refresh_config(env)
    prefix = find_tag_refresh(config.script, python=python)
    return run_tag_refresh(
        changed_list, command_prefix=prefix, runner=runner, notice=notice
    )
