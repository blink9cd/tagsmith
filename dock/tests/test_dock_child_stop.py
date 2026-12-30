"""``td_dispatch._run_child_argv`` when a Stop lands while its child is being started.

The Dock's Stop sends one SIGINT to the whole process group. These tests do not race that
window; they force it. A wrapper process of its own session patches a seam on the way to
its child and sends the signal there: before the child exists, to the wrapper alone while
it is still inside the fork, inside the forked child before its program has begun, and once
the child is ready but ``Popen`` has not yet returned. The rest runs in this process: the
exit code, the time limit, the child's bounded wait, and the signal state put back on every
path.
"""

from __future__ import annotations

import os
import signal
import subprocess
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
import td_dispatch  # noqa: E402 - dock/src inserted above
from bounded_run import run_bounded  # noqa: E402 - on sys.path through dock_case

#: How long a wrapper may take before the test gives up on it; generous, for a busy machine.
_WRAPPER_TIMEOUT_S = 60.0

#: The child: notes that it began, notes each SIGINT, and ends 130 a while after the
#: first, so a second one would be noted too. Untouched, it ends 0, but only near the
#: runner's own limit, so a slow signal is not taken for a lost one. argv[1] is its folder.
_CHILD = """
import signal, sys, time
from pathlib import Path

folder = Path(sys.argv[1])
caught = []


def on_int(signum, frame):
    caught.append(signum)
    (folder / "caught").write_text(str(len(caught)), encoding="utf-8")


signal.signal(signal.SIGINT, on_int)
(folder / "ready").write_text("ok", encoding="utf-8")
for _ in range(500):
    if caught:
        break
    time.sleep(0.05)
for _ in range(20 if caught else 0):
    time.sleep(0.05)
sys.exit(130 if caught else 0)
"""

#: The wrapper process: puts the dock on its path, runs the seam patch, then the runner.
#: The patch goes before the import, so a fork hook it registers runs before the module's.
#: argv is the dock folder, its src folder, the child's folder, the child, and the patch.
_WRAPPER = """
import os, signal, subprocess, sys, time
from pathlib import Path

dock_dir, src_dir, folder, child, patch = sys.argv[1:]
sys.path[:0] = [src_dir, dock_dir]

wrapper_pid = os.getpid()


def stop_group():
    assert os.getpgrp() == wrapper_pid, "the wrapper must lead its own group"
    os.killpg(wrapper_pid, signal.SIGINT)


exec(patch)
import dock, td_dispatch

sys.exit(td_dispatch._run_child_argv([sys.executable, "-I", "-c", child, folder], timeout_s=30.0))
"""

#: The Stop lands before ``Popen`` has started anything.
_STOP_BEFORE_CHILD = """
real_popen = subprocess.Popen


def popen(*args, **kwargs):
    stop_group()
    return real_popen(*args, **kwargs)


subprocess.Popen = popen
"""

#: The Stop lands once the child is ready, before ``Popen`` hands it back.
_STOP_BEFORE_RETURN = """
real_popen = subprocess.Popen


def popen(*args, **kwargs):
    child = real_popen(*args, **kwargs)
    while not (Path(folder) / "ready").is_file() and child.poll() is None:
        time.sleep(0.01)
    stop_group()
    return child


subprocess.Popen = popen
"""

#: The Stop lands in the forked child while it still has the wrapper's handler, which
#: the child's program would never hear about.
_STOP_INSIDE_FORK = """
real_signal = signal.signal


def set_signal(signum, handler):
    if os.getpid() != wrapper_pid:
        stop_group()
    return real_signal(signum, handler)


signal.signal = set_signal
"""

#: The Stop reaches the wrapper alone, before it is back from the fork: the sender listed
#: the group before the child joined it. The wait gives a child that does not wait for the
#: wrapper the time to begin its program, so such a child always misses the signal.
_STOP_DURING_FORK = """
def after_fork():
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not (Path(folder) / "ready").is_file():
        time.sleep(0.01)
    os.kill(wrapper_pid, signal.SIGINT)


os.register_at_fork(after_in_parent=after_fork)
"""

#: The wrapper dies inside the fork, with the child's own time limit out of the way.
_WRAPPER_DIES = """
os.register_at_fork(after_in_parent=lambda: os.kill(wrapper_pid, signal.SIGKILL))
import dock, td_dispatch

td_dispatch._RELEASE_WAIT_S = 600.0
"""


@unittest.skipIf(sys.platform == "win32", "POSIX process-group SIGINT")
class StopWhileStartingTest(unittest.TestCase):
    """One group SIGINT, delivered at a chosen point of the child's start."""

    def setUp(self) -> None:
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.folder = Path(tempdir.name).resolve()

    def _run(self, patch: str) -> subprocess.CompletedProcess[str]:
        """Run the wrapper with *patch* sending the signal; `run_bounded` gives it a session."""
        return run_bounded(
            [
                *(sys.executable, "-I", "-c", _WRAPPER),
                *(str(_DOCK_DIR), str(_SRC_DIR), str(self.folder), _CHILD, patch),
            ],
            timeout=_WRAPPER_TIMEOUT_S,
        )

    def _assert_never_ran(self, done: subprocess.CompletedProcess[str]) -> None:
        """The wrapper outlived the signal, and the child ended by it before its program."""
        self.assertNotIn("KeyboardInterrupt", done.stderr)
        self.assertEqual(done.returncode, -signal.SIGINT % 256, done.stderr)
        self.assertFalse((self.folder / "ready").exists(), "the child's program ran")

    def test_stop_before_the_child_exists_still_ends_the_job(self) -> None:
        self._assert_never_ran(self._run(_STOP_BEFORE_CHILD))

    def test_stop_inside_the_fork_still_ends_the_job(self) -> None:
        self._assert_never_ran(self._run(_STOP_INSIDE_FORK))

    def test_stop_that_only_the_wrapper_gets_during_the_fork_ends_the_job(self) -> None:
        self._assert_never_ran(self._run(_STOP_DURING_FORK))

    def test_a_child_whose_wrapper_died_in_the_fork_does_not_hang(self) -> None:
        # The child holds the captured streams, so a hung one runs into the time limit.
        self._run(_WRAPPER_DIES)
        self.assertFalse((self.folder / "ready").exists(), "the child's program ran")

    def test_stop_before_popen_returns_reaches_the_child_exactly_once(self) -> None:
        done = self._run(_STOP_BEFORE_RETURN)
        self.assertNotIn("KeyboardInterrupt", done.stderr)
        self.assertEqual(done.returncode, 130, done.stderr)
        self.assertEqual((self.folder / "caught").read_text(encoding="utf-8"), "1")


class RunnerInProcessTest(unittest.TestCase):
    """The runner's exit codes and the signal state it leaves behind."""

    def setUp(self) -> None:
        def mine(_signum: int, _frame: object) -> None:
            """A handler only this test installs, so its return is recognizable."""

        self.handler = mine
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        signal.signal(signal.SIGINT, mine)

    def _assert_signals_restored(self) -> None:
        """This test's handler is back, and ``SIGINT`` is not left blocked."""
        self.assertIs(signal.getsignal(signal.SIGINT), self.handler)
        if sys.platform != "win32":
            self.assertNotIn(
                signal.SIGINT, signal.pthread_sigmask(signal.SIG_BLOCK, ())
            )

    def test_the_childs_exit_code_comes_back(self) -> None:
        code = td_dispatch._run_child_argv(
            [sys.executable, "-I", "-c", "raise SystemExit(3)"]
        )
        self.assertEqual(code, 3)
        self._assert_signals_restored()

    def test_a_child_past_its_time_limit_is_killed(self) -> None:
        code = td_dispatch._run_child_argv(
            [sys.executable, "-I", "-c", "import time; time.sleep(60)"], timeout_s=0.05
        )
        self.assertEqual(code, 124)
        self._assert_signals_restored()

    def test_a_child_that_ignores_kill_still_returns_124_and_restores_signals(
        self,
    ) -> None:
        events: list[tuple[object, ...]] = []
        fake_proc = mock.MagicMock()
        fake_proc.pid = 5151

        def fake_wait(*, timeout: float | None = None) -> int:
            events.append(("wait", timeout))
            raise subprocess.TimeoutExpired(cmd=["py"], timeout=timeout or 0.0)

        def fake_kill(pid: int, fallback: object) -> None:
            events.append(("kill", pid, fallback))

        def fake_start(_argv: list[str]) -> mock.MagicMock:
            def sentinel(_signum: int, _frame: object) -> None:
                pass

            signal.signal(signal.SIGINT, sentinel)
            td_dispatch._active_child_pgid[:] = [fake_proc.pid]
            return fake_proc

        fake_proc.wait.side_effect = fake_wait
        with (
            mock.patch.object(td_dispatch, "_start_child", side_effect=fake_start),
            mock.patch.object(
                td_dispatch.td_compound, "kill_process_group", side_effect=fake_kill
            ),
        ):
            code = td_dispatch._run_child_argv(["py", "-c", "pass"], timeout_s=0.05)
        self.assertEqual(code, 124)
        self.assertEqual(
            events,
            [
                ("wait", 0.05),
                ("kill", 5151, fake_proc.kill),
                ("wait", td_dispatch._KILL_WAIT_S),
            ],
        )
        self.assertEqual(td_dispatch._active_child_pgid, [])
        self._assert_signals_restored()

    def test_a_child_that_cannot_start_leaves_the_signals_as_they_were(self) -> None:
        with (
            mock.patch("subprocess.Popen", side_effect=OSError("no such program")),
            self.assertRaisesRegex(OSError, "no such program"),
        ):
            td_dispatch._run_child_argv(["missing"])
        self._assert_signals_restored()

    @unittest.skipIf(sys.platform == "win32", "no fork, so no fork hook")
    def test_the_fork_hook_leaves_every_other_fork_alone(self) -> None:
        # An error in a fork hook never reaches the caller, only this hook.
        with mock.patch("sys.unraisablehook") as unraisable:
            child = subprocess.Popen(
                [sys.executable, "-I", "-c", ""], preexec_fn=os.getpid
            )
            self.assertEqual(child.wait(timeout=_WRAPPER_TIMEOUT_S), 0)
        unraisable.assert_not_called()

    @unittest.skipIf(sys.platform == "win32", "no fork, so no pipe to leak")
    def test_a_stop_while_the_pipe_is_made_leaks_nothing_and_ends_the_job(self) -> None:
        real_pipe = os.pipe
        made: list[int] = []

        def pipe_then_stop() -> tuple[int, int]:
            if made:  # Popen's own pipe
                return real_pipe()
            made.extend(real_pipe())
            signal.raise_signal(signal.SIGINT)
            return made[0], made[1]

        def interrupt(_signum: int, _frame: object) -> None:
            """Stand in for KeyboardInterrupt, which would end the test run itself."""
            raise InterruptedError("the wrapper was interrupted")

        self.handler = interrupt
        signal.signal(signal.SIGINT, interrupt)
        with mock.patch("os.pipe", pipe_then_stop):
            code = td_dispatch._run_child_argv([sys.executable, "-I", "-c", ""])
        self.assertEqual(code, -signal.SIGINT)
        self._assert_signals_restored()
        for descriptor in made:
            with self.assertRaises(OSError):
                os.fstat(descriptor)

    @unittest.skipIf(sys.platform == "win32", "POSIX inherits signal dispositions")
    def test_the_child_starts_with_the_default_disposition(self) -> None:
        probe = (
            "import signal, sys\n"
            "handler = signal.getsignal(signal.SIGINT)\n"
            "sys.exit(0 if handler is signal.default_int_handler else 9)\n"
        )
        code = td_dispatch._run_child_argv([sys.executable, "-I", "-c", probe])
        self.assertEqual(code, 0)


@unittest.skipIf(sys.platform == "win32", "no fork, so nothing waits")
class StoppedDuringForkTest(unittest.TestCase):
    """What the forked child makes of the wrapper's word, or of its silence."""

    def setUp(self) -> None:
        self.word, self.wrapper_end = os.pipe()
        self.addCleanup(os.close, self.word)

    def test_each_word_is_read(self) -> None:
        self.addCleanup(os.close, self.wrapper_end)
        for word, stopped in ((td_dispatch._GO, False), (td_dispatch._STOP, True)):
            with self.subTest(word=word):
                os.write(self.wrapper_end, word)
                self.assertIs(td_dispatch._stopped_during_fork(self.word), stopped)

    def test_a_dead_wrapper_is_an_error(self) -> None:
        os.close(self.wrapper_end)
        with self.assertRaisesRegex(ChildProcessError, "wrapper"):
            td_dispatch._stopped_during_fork(self.word)

    def test_a_silent_wrapper_is_an_error_after_the_bound(self) -> None:
        self.addCleanup(os.close, self.wrapper_end)
        with (
            mock.patch.object(td_dispatch, "_RELEASE_WAIT_S", 0.01),
            self.assertRaisesRegex(ChildProcessError, "wrapper"),
        ):
            td_dispatch._stopped_during_fork(self.word)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
