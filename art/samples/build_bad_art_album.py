#!/usr/bin/env python3
"""Build a synthetic album with badly kept cover art, for hand-verifying `tagsmith art`.

Input: an output folder that does not exist yet (``--output``). Output: that folder,
holding three silent MP3 tracks built from generated images, no sidecar file:

* track 1 carries a 1250 by 1000 front cover with EXIF and a JPEG comment, plus a back
  cover (a second picture);
* tracks 2 and 3 each carry their own square 1000 by 1000 front cover, so no cover is
  shared by most tracks and the earliest track's is the album's.

Every name, tag, and image is invented: no real recording or personal data is used.
Run ``art.py --mode scan --album <output>`` on it and compare with ``README.md``.
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE2, TRCK
from PIL import Image

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above

#: Exit codes returned by `main`.
_EXIT_OK: Final = 0
_EXIT_USAGE: Final = 2

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: The invented album's names.
_ARTIST: Final = "Example Band"
_ALBUM: Final = "Bad Art Album"
_TITLES: Final = ("First Song", "Second Song", "Third Song")
#: EXIF tag 0x010F, the camera make, set on the oversized rectangle.
_EXIF_MAKE: Final = 0x010F
_FRONT: Final = 3
_BACK: Final = 4


def _jpeg(
    width: int, height: int, color: tuple[int, int, int], *, tagged: bool
) -> bytes:
    """A JPEG of one color with a contrasting corner; *tagged* adds EXIF and a comment."""
    image = Image.new("RGB", (width, height), color)
    image.paste((240, 240, 240), (0, 0, width // 4, height // 4))
    params: dict[str, object] = {"quality": 85}
    if tagged:
        exif = Image.Exif()
        exif[_EXIF_MAKE] = "Example Camera"
        params.update(exif=exif.tobytes(), comment=b"scanned at home")
    out = io.BytesIO()
    image.save(out, "JPEG", **params)
    return out.getvalue()


def _write_track(
    path: Path, number: int, pictures: Sequence[tuple[int, bytes]]
) -> None:
    """Write one silent MP3 with the album tags and the (type, JPEG) pictures."""
    path.write_bytes(_AUDIO_FRAME)
    tag = ID3()
    tag.add(TPE2(encoding=3, text=[_ARTIST]))
    tag.add(TALB(encoding=3, text=[_ALBUM]))
    tag.add(TIT2(encoding=3, text=[_TITLES[number - 1]]))
    tag.add(TRCK(encoding=3, text=[f"{number}/{len(_TITLES)}"]))
    for kind, data in pictures:
        # A frame is keyed by its description, so each picture needs its own.
        desc = "front" if kind == _FRONT else "back"
        tag.add(APIC(encoding=3, mime="image/jpeg", type=kind, desc=desc, data=data))
    tag.save(path, v2_version=4)


def build_album(output: Path) -> None:
    """Create *output* with the three tracks; the caller checked it does not exist."""
    output.mkdir(parents=True)
    scan = _jpeg(1250, 1000, (150, 60, 60), tagged=True)
    back = _jpeg(600, 600, (60, 60, 150), tagged=False)
    _write_track(output / "01 First Song.mp3", 1, [(_FRONT, scan), (_BACK, back)])
    for number, color in ((2, (60, 150, 60)), (3, (150, 150, 60))):
        square = _jpeg(1000, 1000, color, tagged=False)
        name = f"{number:02d} {_TITLES[number - 1]}.mp3"
        _write_track(output / name, number, [(_FRONT, square)])


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Build a synthetic album with badly kept cover art.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog="Prerequisites: Python >= 3.12 with mutagen and Pillow installed.",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Album folder to create; refused when it already exists.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Build the album named by ``--output``; return 0, or 2 when it already exists."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    args = build_parser().parse_args(argv)
    if args.output.exists():
        print(f"{args.output} exists; choose a folder that does not", file=sys.stderr)
        return _EXIT_USAGE
    build_album(args.output)
    print(f"built {args.output}")
    return _EXIT_OK


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
