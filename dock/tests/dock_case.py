"""Shared fixture for the dock suites: temporary albums, real runs, and the offer rules.

Every album is built here from invented tags and a picture drawn in memory, under a
temporary home whose config folder holds the rules and a sources file with every cover
source off, so no run opens a socket. `AlbumCase.run_action` runs a manifest action's
command as the kit builds it; `offer` decides a button the way the app's DockCore does.
Importers put this ``tests/`` folder on ``sys.path`` and import it; it puts the dock
folder above it, the kit, and the tools' ``src/`` folders there.
"""

from __future__ import annotations

import functools
import hashlib
import io
import os
import sys
import tempfile
import tomllib
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Final

#: The dock folder this suite tests, and the project it sits in.
_TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_TOOL))

import dock  # noqa: E402 - the entry file above; its bootstrap puts the kit on sys.path
from bounded_run import run_bounded  # noqa: E402 - on sys.path once dock is imported

import dk_argv  # noqa: E402 - on sys.path once dock is imported
import dk_manifest  # noqa: E402 - on sys.path once dock is imported
import dk_stream  # noqa: E402 - on sys.path once dock is imported

_PROJECT = _TOOL.parent
sys.path[:0] = [
    str(_PROJECT / "album" / "src"),
    str(_PROJECT / "art" / "src"),
    str(_PROJECT / "fix" / "src"),
]

import ta_sources_config  # noqa: E402 - art's src/, inserted above
from mutagen.id3 import APIC, ID3, Frames  # noqa: E402 - a project dependency
from PIL import Image  # noqa: E402 - a project dependency

#: How long one run of a command or of the entry file may take.
RUN_TIMEOUT_SECONDS: Final = 120
#: The item actions, in the order the window shows their buttons.
ACTIONS: Final = (
    "run",
    "choose-cover",
    "shrink",
    "square",
    "use-shared-cover",
    "use-track-cover",
    "find-cover",
    "undo-art",
    "undo-tags",
    "undo-track-tags",
    "health-undo-gain-album",
    "health-undo-genres-album",
    "undo-identify",
    "scan-album",
    "health-scan-album",
    "identify-album",
    "review-identify",
    "health-gain-album",
    "health-genres-album",
    "prune-backups",
    "clear-backups",
    "use-cover",
    "use-cover-center",
    "use-cover-split",
    "choose-cover-center",
    "choose-cover-split",
    "square-center",
    "square-split",
)
#: The global actions, in manifest order.
GLOBAL_ACTIONS: Final = (
    "sweep",
    "art-sweep",
    "art-sweep-find",
    "restart-sweep",
    "restart-art-sweep",
    "scan-library-tags",
    "scan-library-art",
    "identify-scan-library",
    "identify-find-library",
    "review-identify-library",
    "identify-auto-apply",
    "identify-restart-sweep",
    "health-scan-library",
    "health-gain-library",
    "health-genres-library",
    "clear-library-backups",
    "edit-rules",
)
#: The actions that change the cover's picture from a Fix album row.
PICTURE_CHANGES: Final = (
    "shrink",
    "square",
    "use-shared-cover",
    "use-cover",
    "use-cover-center",
    "use-cover-split",
    "square-center",
    "square-split",
)
#: The cover file names the window tries, in order, before the embedded picture.
COVER_FILES: Final = (
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "front.jpg",
    "front.png",
)
#: The libraries the dock's `--mode install-app` reaches through signed_app.
APP_LIBRARIES: Final = ("signed_app", "launchd_agent", "inkscape_locate", "swift_gate")
#: The rules every album runs with: drop `TENC`, and a size limit the cover is over.
_RULES: Final = (
    'schema = 1\n\n[fields]\nremove = ["TENC"]\n\n[art]\nmin_px = 100\nmax_px = 200\n'
)
#: The tags every track carries; `TENC` is what the tag half removes.
_TAGS: Final = {
    "TPE2": "Example Band",
    "TALB": "First Record",
    "TENC": "Example Encoder",
}
#: One silent MPEG frame, the audio of every track.
_AUDIO: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: The side of the square cover: over `max_px`, so Fix album offers Shrink cover.
BIG_SIDE: Final = 300
#: A cover a few pixels from square: a small mismatch, so Fix album offers Square cover.
NEAR_SQUARE: Final = (190, 188)
#: A cover far from square, within the size limit: Fix album writes both crop previews.
FAR_FROM_SQUARE: Final = (190, 120)
#: The APIC picture type of a front cover.
_FRONT: Final = 3
#: The track names of every built album.
TRACKS: Final = ("01.mp3", "02.mp3")
#: The hover reasons of the two undos when grayed.
UNDO_ART_FIRST: Final = "Undo art first"
NOTHING_IN_ART: Final = "Nothing to undo in the art"
NOTHING_IN_TAGS: Final = "Nothing to undo in the tags"
#: What Shrink, Square and Use shared cover say when the album has no cover at all.
NO_COVER: Final = "No cover to change"


def type_check_dirs(project: Path, target: Path) -> set[Path]:
    """Return mypy search dirs for *target*: explicit ``mypy_path`` or derived."""
    with (project / "pyproject.toml").open("rb") as stream:
        raw = tomllib.load(stream).get("tool", {}).get("mypy", {}).get("mypy_path")
    if isinstance(raw, list):
        return {
            Path(entry.replace("$MYPY_CONFIG_FILE_DIR", str(project))).resolve()
            for entry in raw
        }
    raise AssertionError("no mypy_path declared in pyproject.toml")


def jpeg(size: tuple[int, int]) -> bytes:
    """A plain JPEG of *size*, with no metadata block for the art half to strip."""
    out = io.BytesIO()
    Image.new("RGB", size, (200, 40, 40)).save(out, "JPEG", quality=90)
    return out.getvalue()


def build_album(
    album: Path, *covers: bytes, per_track: Sequence[Sequence[bytes]] = ()
) -> None:
    """Write tracks under *album*, each tagged with `_TAGS` and its front covers.

    By default the tracks are `TRACKS`, each carrying *covers*; given no cover, the
    album has none, so Fix album and art's find search for one. Given *per_track*,
    there is one track per entry instead, `01.mp3` up, carrying that entry's covers,
    so tracks can disagree on their cover.
    """
    album.mkdir(parents=True)
    tracks = (
        {f"{number:02d}.mp3": tuple(own) for number, own in enumerate(per_track, 1)}
        if per_track
        else dict.fromkeys(TRACKS, covers)
    )
    for name, fronts in tracks.items():
        path = album / name
        path.write_bytes(_AUDIO)
        tag = ID3()
        for frame, value in _TAGS.items():
            tag.add(Frames[frame](encoding=3, text=[value]))
        for cover in fronts:
            tag.add(
                APIC(encoding=3, mime="image/jpeg", type=_FRONT, desc="", data=cover)
            )
        tag.save(path, v2_version=4)


def front_covers(album: Path) -> dict[str, list[bytes]]:
    """Each track under *album*, by name, to its front covers' bytes, in tag order."""
    return {
        path.name: [
            frame.data for frame in ID3(path).getall("APIC") if frame.type == _FRONT
        ]
        for path in sorted(album.glob("*.mp3"))
    }


def digests(album: Path) -> dict[str, str]:
    """Each file directly under *album*, by name, to its SHA-256."""
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in album.iterdir()
        if path.is_file()
    }


def value_at(document: Any, path: str) -> Any:
    """The value at dotted *path* in *document*, as the window reads a record."""
    return functools.reduce(lambda node, part: node[part], path.split("."), document)


def _exceeds(values: Mapping[str, str], field: str, above: int) -> bool:
    """Whether *values*' *field* is a whole number above *above* (DockCore's `exceeds`)."""
    value = values.get(field, "")
    return value.isdigit() and int(value) > above


def offer(
    manifest: dk_manifest.Manifest, name: str, row: str, values: Mapping[str, str]
) -> str | None:
    """None when *name* is offered on a finished *row* run with *values*, else its reason.

    DockCore's reading of the rules: the row's action must be in `offered_on`; then a
    rule that holds offers it, and a failed one grays it with its first `because` whose
    field is above its bound, else the rule's own reason.
    """
    # Mirrors the app's `Offer.offers` and `Offer.grayedReason` (and `_exceeds` mirrors
    # `Offer.exceeds`) in the kit's app/Sources/DockCore/Confirmations.swift, which has
    # no Python twin; keep the three in step with it.
    action = manifest.actions[name]
    if row not in action.offered_on:
        return f"not offered on {row}"
    if action.offer_when is None or _exceeds(values, *action.offer_when):
        return None
    for cause in action.offer_because:
        if _exceeds(values, cause.field, cause.above):
            return cause.reason
    return action.offer_reason


def callouts_shown(
    manifest: dk_manifest.Manifest,
    name: str,
    values: Mapping[str, str],
    record: Mapping[str, Any],
) -> list[tuple[str, str, str | None]]:
    """The (tone, line, settling action) of each callout a *name* row shows.

    DockCore's reading: a callout whose field is above its bound is shown, its text
    filled from *values* and then *record*'s top-level text, or its fallback from
    *values* alone when *record* lacks a field the text names.
    """
    # Mirrors the app's `Callouts.evaluate` in the kit's app/Sources/DockCore/
    # Callouts.swift, which has no Python twin; keep the two in step.
    texts = {key: value for key, value in record.items() if isinstance(value, str)}
    shown = []
    for callout in manifest.actions[name].callouts:
        if not _exceeds(values, callout.field, callout.above):
            continue
        try:
            line = dk_manifest.fill_template(callout.text, {**texts, **values})
        except KeyError:
            if callout.fallback_text is None:
                raise
            line = dk_manifest.fill_template(callout.fallback_text, values)
        shown.append((callout.tone, line, callout.action))
    return shown


def recorded_pictures(
    manifest: dk_manifest.Manifest, name: str, record: Any, folder: Path
) -> dict[str, Path | None]:
    """Where *record*, in *folder*, puts *name*'s before and after; None for no cover.

    Read at the paths the manifest's `media` names, a path the record lacks raising
    KeyError. Each picture must be a regular file inside *folder*, reached through no
    link, since the app opens nothing else.
    """
    media = manifest.actions[name].media or manifest.media
    if media is None:
        raise AssertionError(f"{name} declares no media")
    pictures: dict[str, Path | None] = {}
    for side, path in (("before", media.before), ("after", media.after)):
        relative = value_at(record, path)
        if relative is None:
            pictures[side] = None
            continue
        picture = folder / relative
        expected = Path(os.path.realpath(folder)) / relative
        if not picture.is_file() or Path(os.path.realpath(picture)) != expected:
            raise AssertionError(f"{name}'s {side} is no plain file there: {relative}")
        pictures[side] = picture
    return pictures


class Ran:
    """One real run of a manifest action: its exit code, stdout, and summary values."""

    def __init__(
        self, manifest: dk_manifest.Manifest, name: str, code: int, stdout: str
    ) -> None:
        """Keep the run's outcome and read its values with the kit's own reader."""
        self.name = name
        self.code = code
        self.stdout = stdout
        self.values = dk_manifest.summary_values(manifest, stdout, action=name)
        self.summary = dk_manifest.render_summary(manifest, stdout, code, action=name)
        self.record = dk_stream.record_path(manifest.record_for(name), stdout)


class AlbumCase(unittest.TestCase):
    """A temporary home with the rules in their default place, and a runner for actions.

    The config sits under the home's `.config/tagsmith/` and the runs get no
    `XDG_CONFIG_HOME`, so every run reads it the way a Finder drop does.
    """

    manifest: ClassVar[dk_manifest.Manifest]
    root: ClassVar[Path]
    rules: ClassVar[Path]
    env: ClassVar[dict[str, str]]

    @classmethod
    def setUpClass(cls) -> None:
        """Make the home, its config folder, the rules, and a sources file with none on."""
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name).resolve()
        # Where a Finder drop reads its config: no XDG_CONFIG_HOME, so ~/.config.
        tool_config = cls.root / ".config" / "tagsmith"
        tool_config.mkdir(parents=True)
        cls.rules = tool_config / "rules.toml"
        cls.rules.write_text(_RULES, encoding="utf-8", newline="\n")
        sources = tool_config / "sources.toml"
        off = "".join(
            f"[{name}]\nenabled = false\n" for name in ta_sources_config.SOURCE_ORDER
        )
        sources.write_text(off, encoding="utf-8", newline="\n")
        sources.chmod(0o600)
        # Only PATH and HOME (plus essential Windows system vars), as a drop carries.
        cls.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(cls.root),
            "USERPROFILE": str(cls.root),
        }
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT"):
            if key in os.environ:
                cls.env[key] = os.environ[key]
        cls.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    @classmethod
    def run_action(cls, name: str, album: Path) -> Ran:
        """Run action *name*'s command on *album*, as the kit builds it, isolated."""
        argv = dk_argv.action_argv(
            cls.manifest.actions[name],
            cls.manifest.tool_dir,
            album,
            {"": sys.executable},
        )
        done = run_bounded(
            [argv[0], "-I", "-B", *argv[1:]],
            timeout=RUN_TIMEOUT_SECONDS,
            env=cls.env,
            cwd=cls.root,
        )
        return Ran(cls.manifest, name, done.returncode, done.stdout)
