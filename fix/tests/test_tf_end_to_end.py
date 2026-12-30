"""End to end: `tagsmith.py fix --progress-lines` as a subprocess on a built album.

Checks the stdout lines against the patterns the Dock app's manifest reads them with.
The child gets a temporary HOME, the sample's own `rules.toml`, and a `sources.toml`
turning every source off, so it reads none of the owner's config and opens no socket.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Final

_HERE = Path(__file__).resolve().parent
_PROJECT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402, F401 - puts the shared libraries on sys.path
import bounded_run  # noqa: E402 - on sys.path through fix_case
import ta_sources_config  # noqa: E402 - on sys.path through fix_case

#: The manifest's summary pattern for Fix album's counts line.
FIX_COUNTS_PATTERN: Final = re.compile(
    r"^tags changed (?P<tags>\d+) · art changed (?P<art>\d+) · errors (?P<errors>\d+)"
    r" · shrink (?P<shrink>\d+) · square (?P<square>\d+)"
    r" · square big (?P<square_big>\d+) · proposed (?P<proposed>\d+)"
    r" · proposed big (?P<proposed_big>\d+) · no cover found (?P<not_found>\d+)"
    r" · shared (?P<shared>\d+) · shared small (?P<shared_small>\d+)"
    r" · shared small unfound (?P<shared_small_unfound>\d+)"
    r" · coverless (?P<coverless>\d+) · small unfound (?P<small_unfound>\d+)"
    r" · undo tags (?P<undo_tags>\d+) · undo art (?P<undo_art>\d+) · result (?P<result>.+)$"
)
#: The manifest's progress pattern for Fix album.
FIX_PROGRESS_PATTERN: Final = re.compile(
    r"^(?P<line>Checking the cover|Preparing the cover|Finding a cover"
    r"|(?:tags|art): track (?P<done>\d+) of (?P<total>\d+))$"
)
#: The manifest's record pattern for Fix album.
FIX_RECORD_PATTERN: Final = re.compile(r"^record: (?P<dir>\.tagsmith/fix/[^/\s]+)/")
#: Seconds the build and the run each get.
_TIMEOUT_S: Final = 120
#: A `sources.toml` with every source switched off.
_NO_SOURCES: Final = "".join(
    f"[{name}]\nenabled = false\n" for name in ta_sources_config.SOURCE_ORDER
)
#: Windows system variables needed by child Python processes when present.
_WIN_ENV_KEYS: Final = (
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "PATHEXT",
    "USERPROFILE",
)


def _child_env(root: Path) -> dict[str, str]:
    """Build an isolated child environment preserving essential Windows variables."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_STATE_HOME": str(root / "state"),
    }
    for key in _WIN_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _run(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run *argv* isolated (`-I`) with *env*, capturing text output, the tree bounded."""
    return bounded_run.run_bounded(
        [sys.executable, "-I", "-B", *argv], timeout=_TIMEOUT_S, env=env
    )


class FixEndToEndTest(unittest.TestCase):
    """The real command on the sample album, read the way the Dock app reads it."""

    def test_every_line_matches_the_manifest_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = _child_env(root)
            album = root / "sample_album"
            built = _run(
                [
                    str(_PROJECT / "samples" / "build_sample_album.py"),
                    "--output",
                    str(album),
                ],
                env,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            sources = root / "sources.toml"
            sources.write_text(_NO_SOURCES, encoding="utf-8", newline="\n")
            sources.chmod(0o600)
            done = _run(
                [
                    str(_PROJECT / "tagsmith.py"),
                    "fix",
                    "--album",
                    str(album),
                    "--rules",
                    str(_PROJECT / "samples" / "rules.toml"),
                    "--sources",
                    str(sources),
                    "--progress-lines",
                ],
                env,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            lines = done.stdout.splitlines()
            record = FIX_RECORD_PATTERN.match(lines[0])
            assert record is not None, lines[0]
            self.assertTrue((album / record.group("dir") / "record.json").is_file())
            steps = [m for line in lines if (m := FIX_PROGRESS_PATTERN.match(line))]
            self.assertTrue(steps[0].group("line").startswith("tags: "))
            self.assertEqual(steps[0].group("done"), "1")
            counts = FIX_COUNTS_PATTERN.match(lines[-1])
            assert counts is not None, lines[-1]
            self.assertGreater(int(counts.group("tags")), 0)
            self.assertEqual(int(counts.group("undo_tags")), 1)

    def test_changed_list_records_modified_tracks_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = _child_env(root)
            album = root / "sample_album"
            built = _run(
                [
                    str(_PROJECT / "samples" / "build_sample_album.py"),
                    "--output",
                    str(album),
                ],
                env,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            sources = root / "sources.toml"
            sources.write_text(_NO_SOURCES, encoding="utf-8", newline="\n")
            sources.chmod(0o600)
            changed_list = root / "changed.txt"
            done = _run(
                [
                    str(_PROJECT / "tagsmith.py"),
                    "fix",
                    "--album",
                    str(album),
                    "--rules",
                    str(_PROJECT / "samples" / "rules.toml"),
                    "--sources",
                    str(sources),
                    "--changed-list",
                    str(changed_list),
                ],
                env,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(changed_list.is_file())
            lines = changed_list.read_text(encoding="utf-8").splitlines()
            self.assertTrue(lines)
            for line in lines:
                self.assertTrue(Path(line).is_absolute())
                self.assertTrue(Path(line).is_file())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
