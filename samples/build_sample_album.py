#!/usr/bin/env python3
"""Build a synthetic sample album of minimal MP3s for hand-verifying `tagsmith`.

Generates three silent synthetic MP3 files carrying non-standard frames (`TENC`, `TSSE`,
`PRIV`, `TXXX:Encoder`, ripper `COMM`, kept `COMM`), hard-protected frames (`USLT`,
`APIC`, `TXXX:MP3GAIN_MINMAX`, `TSOA`, plus an APEv2 `MP3GAIN_MINMAX` item), untypable
characters (subscript `2`, curly apostrophe, en dash, ellipsis, NBSP, accented `e`), and
one clean track. For the Entry 1B consistency checks it adds an ID3v2.3 tag to upgrade,
a stray APEv2 item beside the MP3Gain one, unpadded track numbers, a doubled space, a
featuring credit, an album sort value differing from the title only in case and
spacing, and two filenames off the track pattern. The
artist, titles, and album are invented placeholders; no real recordings or personal data
are included.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    PRIV,
    TALB,
    TCOM,
    TCON,
    TDRC,
    TENC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TSOA,
    TSSE,
    TXXX,
    USLT,
)

_PROJECT_DIR = Path(__file__).resolve().parents[1]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above

#: Exit codes returned by `main`.
_EXIT_OK: Final = 0
_EXIT_USAGE: Final = 2

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_SILENT_MP3_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: Minimal fake JPEG payload for the synthetic `APIC` cover frame.
_COVER_BYTES: Final = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + bytes(16)

#: Help epilog stating prerequisites and typical usage.
_EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen installed (see pyproject.toml).

Typical workflow:
  1. python samples/build_sample_album.py --output <scratch>/sample_album
  2. python tagsmith.py album --album <scratch>/sample_album --mode scan --rules samples/rules.toml
"""


#: APEv2 items in the first track's tail: one MP3Gain item kept, one stray item dropped.
_APE_ITEMS: Final = (
    (b"MP3GAIN_MINMAX", b"000,210"),
    (b"Comment", b"stray sample value"),
)
#: The invented artist every sample track credits.
_ARTIST: Final = "The Invented Quartet"
#: The album title the second and third tracks carry (the first has a curly apostrophe).
_ALBUM: Final = "Sample's Album"


def _ape_tail() -> bytes:
    """Build a valid APEv2 tag tail (footer only) holding `_APE_ITEMS`."""
    body = b"".join(
        struct.pack("<II", len(value), 0) + key + b"\x00" + value
        for key, value in _APE_ITEMS
    )
    footer = struct.pack(
        "<8sIIII8s", b"APETAGEX", 2000, len(body) + 32, len(_APE_ITEMS), 0, bytes(8)
    )
    return body + footer


def _write_mp3(
    path: Path,
    *,
    frames: Sequence[object],
    v2_version: int = 3,
    tail: bytes = b"",
) -> None:
    """Write one synthetic silent MP3 to *path* with ID3v2 *frames* and optional *tail*."""
    path.write_bytes(_SILENT_MP3_FRAME)
    id3 = ID3()
    for frame in frames:
        id3.add(frame)
    id3.save(path, v2_version=v2_version)
    if tail:
        with path.open("ab") as handle:
            handle.write(tail)


def build_sample_album(output_dir: Path) -> tuple[Path, ...]:
    """Create the three synthetic sample MP3 tracks inside *output_dir* and return them."""
    output_dir.mkdir(parents=True, exist_ok=True)
    track1 = output_dir / "01 Cafe - H2O.mp3"
    track2 = output_dir / "02 Second Track.mp3"
    track3 = output_dir / f"03 - {_ARTIST} - Clean Track.mp3"

    _write_mp3(
        track1,
        frames=[
            TIT2(encoding=3, text=["Caf\u00e9 \u2013 H\u2082O"]),
            TPE1(encoding=3, text=["The Invented\u00a0Quartet"]),
            TPE2(encoding=3, text=[_ARTIST]),
            TALB(encoding=3, text=["Sample\u2019s Album"]),
            TRCK(encoding=3, text=["1/3"]),
            TPOS(encoding=3, text=["1/1"]),
            TDRC(encoding=3, text=["2024"]),
            TCON(encoding=3, text=["Indie"]),
            TSOA(encoding=3, text=["sample's  album"]),
            TENC(encoding=3, text=["LAME 3.100"]),
            PRIV(owner="com.example.sample", data=b"sample-priv"),
            TXXX(encoding=3, desc="Encoder", text=["LAME 3.100"]),
            COMM(encoding=3, lang="eng", desc="Rip", text=["Ripped by SampleGroup"]),
            COMM(
                encoding=3,
                lang="eng",
                desc="MyNotes",
                text=["Don\u2019t touch this note"],
            ),
            TXXX(encoding=3, desc="MP3GAIN_MINMAX", text=["000,210"]),
            USLT(
                encoding=3,
                lang="eng",
                desc="",
                text="Caf\u00e9\u2019s lyrics stay untouched",
            ),
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,
                desc="Cover",
                data=_COVER_BYTES,
            ),
        ],
        v2_version=3,
        tail=_ape_tail(),
    )
    _write_mp3(
        track2,
        frames=[
            TIT2(
                encoding=3,
                text=["Don\u2019t Stop\u2026 Now (feat. Placeholder Guest)"],
            ),
            TPE1(encoding=3, text=["The Invented  Quartet"]),
            TPE2(encoding=3, text=[_ARTIST]),
            TALB(encoding=3, text=[_ALBUM]),
            TRCK(encoding=3, text=["2/3"]),
            TDRC(encoding=3, text=["2024"]),
            TCON(encoding=3, text=["Indie"]),
            TCOM(encoding=3, text=["Sample Composer"]),
            TSSE(encoding=3, text=["Lavf58.76.100"]),
            TXXX(encoding=3, desc="CustomNote", text=["Unruled note"]),
        ],
        v2_version=4,
    )
    _write_mp3(
        track3,
        frames=[
            TIT2(encoding=3, text=["Clean Track"]),
            TPE1(encoding=3, text=[_ARTIST]),
            TPE2(encoding=3, text=[_ARTIST]),
            TALB(encoding=3, text=[_ALBUM]),
            TRCK(encoding=3, text=["03/03"]),
            TDRC(encoding=3, text=["2024"]),
            TCON(encoding=3, text=["Indie"]),
        ],
        v2_version=4,
    )
    return (track1, track2, track3)


def build_parser() -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `build_sample_album.py`."""
    parser = argparse.ArgumentParser(
        description="Generate a synthetic sample album of minimal MP3s for tagsmith.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Destination album folder to create; must be missing or empty.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI options, build the sample album, and return exit code 0 or 2."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser()
    args = parser.parse_args(argv)
    output: Path = args.output
    if os.path.lexists(output) and (
        output.is_symlink() or not output.is_dir() or any(output.iterdir())
    ):
        print(
            f"{parser.prog}: --output must be a missing or empty directory",
            file=sys.stderr,
        )
        return _EXIT_USAGE
    build_sample_album(output)
    return _EXIT_OK


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
