"""Dispatch item and global Dock actions to ``tagsmith.py``, rules editor, and identify UI.

Called internally by ``dock.py`` with ``--dispatch <mode>`` from ``tagsmith.dock.json``.
Accepts ``--library`` and ``--auto-tag-refresh`` from the Dock app's Settings window and
passes ``--changed-list`` + ``tag_refresh`` after write-performing actions when enabled.
"""

from __future__ import annotations

import argparse
import functools
import os
import select
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import FrameType
from typing import Final

import help_formatter
import stdio_utf8
import td_compound
import td_health
import td_identify_dispatch
import td_identify_server
import td_rules_server
import td_scan
import td_tag_refresh
from ts_errors import ConfigError

#: The project's main CLI dispatcher, invoked for fix, album, art, and sweep.
TAGSMITH_SCRIPT: Final = Path(__file__).resolve().parents[2] / "tagsmith.py"
#: Default music library location matching ``library_walk.DEFAULT_LIBRARY``.
_DEFAULT_LIBRARY_RELPATH: Final = Path("Music") / "Albums"
#: Timeout for an item-scoped child process (280s + 300s tag_refresh < 600s manifest cap).
_ITEM_TIMEOUT_S: Final = 280.0
#: Timeout for ``run`` (leaves room for tag_refresh under 1800s).
_RUN_TIMEOUT_S: Final = 1440.0
#: Timeout for a library sweep child process (leaves room for tag_refresh under 14400s).
_SWEEP_TIMEOUT_S: Final = 14040.0
#: Seconds to wait after terminating a timed-out child process.
_KILL_WAIT_S: Final = 5.0
#: Seconds a forked child waits for the wrapper's word. The word is normally there within
#: milliseconds, so this only bounds a wrapper that is alive but stuck.
_RELEASE_WAIT_S: Final = 30.0
#: The wrapper's word to its forked child: start the program, or a Stop came first.
_GO: Final = b"g"
_STOP: Final = b"s"
#: The pipe end `_release_child` writes to; empty except while `_start_child` forks.
_release_to: Final[list[int]] = []
#: Active child PGID for forwarding one SIGINT on POSIX.
_active_child_pgid: Final[list[int]] = []

#: Fixed subcommand + options before ``--album <item>`` and after ``--album <item>``.
_ART_APPLY: Final = ("art", "--mode", "apply")
_PL: Final = "--progress-lines"
_ITEM_TEMPLATES: Final[Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "run": (("fix",), (_PL,)),
    "undo-art": (("art", "--mode", "undo"), ("--pending", _PL)),
    "undo-tags": (("album", "--mode", "undo"), ("--pending", _PL)),
    "shrink": (_ART_APPLY, ("--shrink", _PL)),
    "square": (_ART_APPLY, ("--square", _PL)),
    "use-shared-cover": (_ART_APPLY, ("--cover", "common", _PL)),
    "use-cover": (_ART_APPLY, ("--cover", "candidate", _PL)),
    "use-cover-center": (_ART_APPLY, ("--cover", "candidate", "--crop", "center", _PL)),
    "use-cover-split": (_ART_APPLY, ("--cover", "candidate", "--crop", "split", _PL)),
    "choose-cover-center": (
        _ART_APPLY,
        ("--cover", "preview", "--crop", "center", _PL),
    ),
    "choose-cover-split": (_ART_APPLY, ("--cover", "preview", "--crop", "split", _PL)),
    "square-center": (_ART_APPLY, ("--square", "--crop", "center", _PL)),
    "square-split": (_ART_APPLY, ("--square", "--crop", "split", _PL)),
}

#: Item modes that dispatch a single fixed template via ``item_argv``.
TEMPLATE_ITEM_MODES: Final = tuple(_ITEM_TEMPLATES)
#: Item modes that require ``--file``.
_FILE_ITEM_MODES: Final = frozenset(
    {"choose-cover", "use-track-cover", "undo-track-tags"}
)
#: Item-scoped dispatch modes accepted under ``--dispatch``.
ITEM_MODES: Final = (
    *TEMPLATE_ITEM_MODES,
    "choose-cover",
    "scan-album",
    "find-cover",
    "use-track-cover",
    "undo-track-tags",
    "clear-backups",
    "prune-backups",
    *td_health.HEALTH_ITEM_MODES,
    *td_identify_dispatch.IDENTIFY_ITEM_MODES,
)
#: Global library/editor dispatch modes accepted under ``--dispatch``.
GLOBAL_MODES: Final = (
    "sweep",
    "art-sweep",
    "art-sweep-find",
    "scan-library-tags",
    "scan-library-art",
    "restart-sweep",
    "restart-art-sweep",
    "clear-library-backups",
    *td_health.HEALTH_GLOBAL_MODES,
    *td_identify_dispatch.IDENTIFY_GLOBAL_MODES,
    "edit-rules",
)
#: All dispatch modes accepted under ``--dispatch``.
DISPATCH_MODES: Final = (*ITEM_MODES, *GLOBAL_MODES)


def item_argv(
    mode: str,
    item: Path,
    *,
    python: str = sys.executable,
    script: Path = TAGSMITH_SCRIPT,
    file: Path | None = None,
) -> list[str]:
    """Build the ``tagsmith.py`` argv for item *mode* on *item*."""
    if mode in _FILE_ITEM_MODES:
        if file is None:
            raise ValueError(f"{mode} requires file")
        if mode == "use-track-cover":
            return td_scan.use_track_cover_argv(
                item, file, python=python, script=script
            )
        if mode == "undo-track-tags":
            return td_scan.undo_track_tags_argv(
                item, file, python=python, script=script
            )
        prefix: tuple[str, ...] = ("art", "--mode", "apply")
        suffix: tuple[str, ...] = ("--cover", str(file), "--progress-lines")
    elif mode in _ITEM_TEMPLATES:
        prefix, suffix = _ITEM_TEMPLATES[mode]
    else:
        raise ValueError(f"unsupported item dispatch mode: {mode}")
    return [python, str(script), *prefix, "--album", str(item), *suffix]


def _resolve_library(library: Path | None, environ: Mapping[str, str]) -> Path:
    """Resolve *library* or default to ``~/Music/Albums``."""
    if library is not None:
        return library.expanduser()
    home = environ.get("HOME")
    base = Path(home) if home else Path.home()
    return base / _DEFAULT_LIBRARY_RELPATH


def _parser() -> argparse.ArgumentParser:
    """Argument parser for internal ``--dispatch`` invocations from the dock manifest."""
    parser = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]),
        description="Dispatch a Dock item or global action to tagsmith.",
        formatter_class=help_formatter.RawNoneHidingFormatter,
    )
    parser.add_argument(
        "--dispatch", required=True, choices=DISPATCH_MODES, help="Dock action."
    )
    parser.add_argument("--item", type=Path, default=None, help="Dropped album folder.")
    parser.add_argument(
        "--file", type=Path, default=None, help="Chosen image or track."
    )
    parser.add_argument(
        "--library", type=Path, default=None, help="Music library folder."
    )
    parser.add_argument("--rules", type=Path, default=None, help="Optional rules.toml.")
    parser.add_argument(
        "--auto-tag-refresh",
        action="store_true",
        default=False,
        help="Run tag_refresh.",
    )
    return parser


def _exec_argv(
    argv: list[str],
) -> int:  # pragma: no cover - replaces process via os.execv on POSIX
    """Replace this process with *argv* so dock_kit signals reach tagsmith directly."""
    if sys.platform == "win32":
        return subprocess.run(argv, check=False, timeout=_SWEEP_TIMEOUT_S).returncode
    os.execv(argv[0], argv)
    return 0


def _outlive_sigint(_signum: int, _frame: FrameType | None) -> None:
    """Outlive ``SIGINT`` and forward it once to the child's process group on POSIX."""
    if sys.platform != "win32" and _active_child_pgid:  # pragma: only-on posix
        pgid = _active_child_pgid.pop(0)
        try:
            os.killpg(pgid, signal.SIGINT)
        except OSError:
            pass


def _release_child() -> None:  # pragma: only-on posix
    """Give the child just forked its word: `_STOP` if a ``SIGINT`` is pending here.

    Runs in the wrapper after every fork that calls fork hooks, a failed one included, and
    does nothing unless `_start_child` is the one forking.
    """
    if sys.platform != "win32" and _release_to:
        os.write(_release_to[0], _STOP if signal.SIGINT in signal.sigpending() else _GO)


if sys.platform != "win32":  # pragma: no branch - one platform per run
    # A registration is permanent, so it is made once, here. The hook is the one place to
    # act between the fork and ``Popen`` waiting for the child's exec.
    os.register_at_fork(after_in_parent=_release_child)  # pragma: only-on posix


def _stopped_during_fork(word: int) -> bool:  # pragma: only-on posix
    """Whether the wrapper's word, read from the pipe *word*, is `_STOP`.

    Raises ChildProcessError when no word comes: the wrapper died, or `_RELEASE_WAIT_S`
    passed. Then nobody can say whether there was a Stop, so the job must not start.
    """
    ready, _, _ = select.select([word], [], [], _RELEASE_WAIT_S)
    said = os.read(word, 1) if ready else b""
    if not said:
        raise ChildProcessError("no word from the wrapper that forked this child")
    return said == _STOP


def _await_release(
    word: int, wrapper_end: int
) -> None:  # pragma: no cover - runs in the forked child, whose coverage is never saved
    """In the forked child, before exec: end it if there was a Stop, else let it start.

    ``SIGINT`` is still blocked here, so one sent to this child is pending and one only the
    wrapper got is in its word. Raising the latter merges the two, since a pending signal is
    held once; unblocking then ends the child, by the default disposition, before its
    program begins. This runs between fork and exec, so it must stay this small; the wrapper
    has no other thread whose lock it could need.
    """
    os.close(wrapper_end)  # or a dead wrapper would never read as end-of-file
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if _stopped_during_fork(word):
        signal.raise_signal(signal.SIGINT)
    if sys.platform != "win32":
        os.setpgrp()
        signal.pthread_sigmask(signal.SIG_UNBLOCK, (signal.SIGINT,))


def _start_child(argv: list[str]) -> subprocess.Popen[bytes]:
    """Start *argv* in its own process group with ``SIGINT`` at default there."""
    if sys.platform == "win32":  # pragma: no branch - one platform per run
        proc = subprocess.Popen(
            argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
        )  # pragma: only-on win32
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # pragma: only-on win32
        return proc  # pragma: only-on win32
    else:  # pragma: only-on posix
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())  # read, not changed
        try:
            signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT,))
            signal.signal(signal.SIGINT, _outlive_sigint)
            word, wrapper_end = os.pipe()
            _release_to.append(wrapper_end)
            try:
                proc = subprocess.Popen(
                    argv,
                    preexec_fn=functools.partial(_await_release, word, wrapper_end),
                )
                _active_child_pgid[:] = [proc.pid]
                return proc
            finally:
                _release_to.clear()
                os.close(word)
                os.close(wrapper_end)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def _run_child_argv(argv: list[str], *, timeout_s: float = _ITEM_TIMEOUT_S) -> int:
    """Run *argv* as a child that a Stop reaches at most once; kill group on timeout."""
    previous = signal.getsignal(signal.SIGINT)
    try:
        proc = _start_child(argv)
        try:
            return proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            td_compound.kill_process_group(proc.pid, proc.kill)
            try:
                proc.wait(timeout=_KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                pass
            return 124
    finally:
        _active_child_pgid.clear()
        signal.signal(signal.SIGINT, previous)


#: Compound item modes handled by ``td_compound`` or ``td_scan``.
_COMPOUND_ITEM_HANDLERS: Final[Mapping[str, Callable[..., int]]] = {
    "scan-album": td_scan.run_scan_album,
    "find-cover": td_compound.run_find_cover,
    "clear-backups": td_compound.run_clear_backups,
    "prune-backups": td_compound.run_prune_backups,
    "identify-album": td_identify_dispatch.run_identify_album,
}


def _run_with_optional_refresh(
    argv: list[str],
    *,
    auto_refresh: bool,
    timeout_s: float,
    prefix: str,
    runner: Callable[[list[str]], int] | None,
    refresh_fn: Callable[[Path], int],
) -> int:
    """Run *argv* directly, or as a child with ``--changed-list`` + ``tag_refresh``."""
    if not auto_refresh:
        exec_runner = _exec_argv if runner is None else runner
        return exec_runner(argv)
    child_runner = (
        (lambda cmd: _run_child_argv(cmd, timeout_s=timeout_s))
        if runner is None
        else runner
    )
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        changed_list = Path(tmp) / "changed.txt"
        code = child_runner([*argv, "--changed-list", str(changed_list)])
        refresh_code = refresh_fn(changed_list)
    return code if code != 0 else refresh_code


def _dispatch_item(
    parsed: argparse.Namespace,
    *,
    auto_refresh: bool,
    runner: Callable[[list[str]], int] | None,
    capture_runner: td_compound.CaptureRunner | None,
    refresh_fn: Callable[[Path], int],
    identify_review_fn: Callable[..., int],
    environ: Mapping[str, str],
) -> int:
    """Dispatch an item-scoped action to ``tagsmith.py`` or the identify review UI."""
    if parsed.item is None:
        print("error: --item is required for item dispatch actions", file=sys.stderr)
        return 2
    if parsed.dispatch in _FILE_ITEM_MODES:
        if parsed.file is None:
            print(f"error: --file is required for {parsed.dispatch}", file=sys.stderr)
            return 2
    elif parsed.file is not None:
        print(
            "error: --file is only allowed for file-picking item modes", file=sys.stderr
        )
        return 2
    if parsed.dispatch == "review-identify":
        return identify_review_fn(
            album=parsed.item.resolve(),
            library=None,
            rules_path=parsed.rules,
            environ=environ,
            auto_refresh=auto_refresh,
            refresh_fn=refresh_fn,
        )
    compound = _COMPOUND_ITEM_HANDLERS.get(parsed.dispatch)
    if compound is not None:
        return compound(
            parsed.item, script=TAGSMITH_SCRIPT, capture_runner=capture_runner
        )
    resolved = td_identify_dispatch.resolve_item_argv(
        parsed.dispatch, parsed.item, script=TAGSMITH_SCRIPT
    )
    if resolved is not None:
        argv, supports_refresh = resolved
    else:
        try:
            argv = item_argv(parsed.dispatch, parsed.item, file=parsed.file)
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        supports_refresh = True
    return _run_with_optional_refresh(
        argv,
        auto_refresh=supports_refresh and auto_refresh,
        timeout_s=_RUN_TIMEOUT_S if parsed.dispatch == "run" else _ITEM_TIMEOUT_S,
        prefix="tagsmith-item-",
        runner=runner,
        refresh_fn=refresh_fn,
    )


def _dispatch_global(
    parsed: argparse.Namespace,
    *,
    auto_refresh: bool,
    runner: Callable[[list[str]], int] | None,
    capture_runner: td_compound.CaptureRunner | None,
    refresh_fn: Callable[[Path], int],
    editor_fn: Callable[..., int],
    identify_review_fn: Callable[..., int],
    environ: Mapping[str, str],
) -> int:
    """Dispatch a global Dock action (sweeps, health, identify, backups, or editor)."""
    if parsed.item is not None or parsed.file is not None:
        flag = "--item" if parsed.item is not None else "--file"
        print(
            f"error: {flag} is not allowed for global dispatch actions", file=sys.stderr
        )
        return 2
    if parsed.dispatch == "review-identify-library":
        root = _resolve_library(parsed.library, environ)
        return identify_review_fn(
            album=None,
            library=root,
            rules_path=parsed.rules,
            environ=environ,
            auto_refresh=auto_refresh,
            refresh_fn=refresh_fn,
        )
    root = _resolve_library(parsed.library, environ)
    resolved = td_identify_dispatch.resolve_global_argv(
        parsed.dispatch, root, script=TAGSMITH_SCRIPT
    )
    if resolved is not None:
        argv, supports_refresh = resolved
        return _run_with_optional_refresh(
            argv,
            auto_refresh=supports_refresh and auto_refresh,
            timeout_s=_SWEEP_TIMEOUT_S,
            prefix="tagsmith-sweep-",
            runner=runner,
            refresh_fn=refresh_fn,
        )
    if parsed.dispatch == "clear-library-backups":
        return td_compound.run_clear_library_backups(
            root, script=TAGSMITH_SCRIPT, capture_runner=capture_runner
        )
    if parsed.dispatch == "edit-rules":
        try:
            return editor_fn(rules_path=parsed.rules, environ=environ)
        except ConfigError as error:
            print(f"edit-rules: {error}", file=sys.stderr)
            return 2
    print(
        f"error: unsupported global dispatch mode: {parsed.dispatch}", file=sys.stderr
    )
    return 2


def main(
    argv: Sequence[str],
    *,
    runner: Callable[[list[str]], int] | None = None,
    capture_runner: td_compound.CaptureRunner | None = None,
    refresh_fn: Callable[[Path], int] | None = None,
    editor_fn: Callable[..., int] = td_rules_server.run_rules_editor,
    identify_review_fn: Callable[..., int] = td_identify_server.serve_identify_review,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Parse ``--dispatch`` arguments and invoke the matching item or global action."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    env = os.environ if environ is None else environ
    try:
        parsed = _parser().parse_args(list(argv))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    tr_config = td_tag_refresh.read_tag_refresh_config(env)
    auto_refresh = td_tag_refresh.should_auto_refresh(
        bool(parsed.auto_tag_refresh), tr_config
    )
    effective_refresh: Callable[[Path], int] = (
        functools.partial(td_tag_refresh.refresh_if_enabled, environ=env)
        if refresh_fn is None
        else refresh_fn
    )
    if parsed.dispatch in ITEM_MODES:
        return _dispatch_item(
            parsed,
            auto_refresh=auto_refresh,
            runner=runner,
            capture_runner=capture_runner,
            refresh_fn=effective_refresh,
            identify_review_fn=identify_review_fn,
            environ=env,
        )
    return _dispatch_global(
        parsed,
        auto_refresh=auto_refresh,
        runner=runner,
        capture_runner=capture_runner,
        refresh_fn=effective_refresh,
        editor_fn=editor_fn,
        identify_review_fn=identify_review_fn,
        environ=env,
    )
