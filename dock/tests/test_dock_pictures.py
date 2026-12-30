"""The picture actions run for real: Use shared cover, Use center crop, Use this cover.

Use shared cover runs on an album whose middle track is bare, and Undo art takes it
back. Square's center crop runs on the previews Fix album itself writes for a cover far from
square. Use this cover needs a proposal, which only art's find writes, and find asks the
network: here it runs in this process with a `FakeFetch` answering for Deezer, so no
socket opens, and the action's own command then applies what it proposed.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - beside this file; puts the kit and tools on sys.path

_PROJECT = _HERE.parents[1]
sys.path[:0] = [
    str(_PROJECT / "fix" / "tests"),
    str(_PROJECT / "art" / "tests"),
    str(_PROJECT / "art"),
]

import art  # noqa: E402 - art's entry module, inserted above
import art_fixtures as af  # noqa: E402 - art's tests/, inserted above
import fix_case  # noqa: E402 - fix's test fixture, inserted above
import run_lock  # noqa: E402 - on sys.path through dock_case
import ta_modes  # noqa: E402 - on sys.path through dock_case
import ta_sources_config  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - beside this file
    BIG_SIDE,
    FAR_FROM_SQUARE,
    NO_COVER,
    AlbumCase,
    Ran,
    build_album,
    callouts_shown,
    digests,
    front_covers,
    jpeg,
    offer,
    recorded_pictures,
)

#: The side of the cover the fake Deezer answers with: within the rules' limits.
_FOUND_SIDE = 150
#: The side of a cover under the rules' minimum.
_SMALL_SIDE = 80
#: The line for one such cover on every track, with no better one found.
_TOO_SMALL = (
    "Embedded cover is below minimum size, and no better one was found: use Choose"
    " cover… to pick a larger image"
)


def _picture_files(case: AlbumCase, album: Path) -> dict[str, bool]:
    """Each of Fix album's pictures, by action, to whether its first file exists."""
    pictures = case.manifest.actions["run"].pictures
    return {p.action: (album / p.files[0]).is_file() for p in pictures}


class SquareCropTest(AlbumCase):
    """A cover far from square: Fix album's previews, then Use center crop under one."""

    def test_square_center_runs_on_the_previews_fix_album_wrote(self) -> None:
        album = self.root / "Wide Album"
        build_album(album, jpeg(FAR_FROM_SQUARE))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.values["square_big"], "1", fixed.stdout)
        self.assertEqual(
            _picture_files(self, album),
            {
                "use-cover": False,
                "use-cover-center": False,
                "use-cover-split": False,
                "square-center": True,
                "square-split": True,
            },
        )
        for name in ("square-center", "square-split"):
            with self.subTest(action=name):
                self.assertIsNone(offer(self.manifest, name, "run", fixed.values))
        cropped = self.run_action("square-center", album)
        self.assertEqual(cropped.code, 0, cropped.stdout)
        self.assertEqual(cropped.summary, "2 changed, 0 errors")
        self.assertEqual(cropped.values["undo_art"], "1")


class SharedCoverTest(AlbumCase):
    """Tracks disagreeing on their cover: Use shared cover gives every track one."""

    def test_use_shared_cover_fills_the_bare_track_and_undo_art_restores_it(
        self,
    ) -> None:
        album = self.root / "Gapped Album"
        common = jpeg((_FOUND_SIDE, _FOUND_SIDE))
        build_album(album, per_track=((common,), (), (common,)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)
        self.assertEqual(fixed.values["shared"], "1", fixed.stdout)
        self.assertIsNone(offer(self.manifest, "use-shared-cover", "run", fixed.values))
        before = digests(album)
        used = self.run_action("use-shared-cover", album)
        self.assertEqual(used.code, 0, used.stdout)
        self.assertEqual(
            front_covers(album),
            dict.fromkeys(("01.mp3", "02.mp3", "03.mp3"), [common]),
        )
        self.assertEqual((album / "folder.jpg").read_bytes(), common)
        undone = self.run_action("undo-art", album)
        self.assertEqual(undone.code, 0, undone.stdout)
        self.assertEqual(digests(album), before)


class UseCoverTest(AlbumCase):
    """An album with no cover: find proposes one offline, and Use this cover applies it."""

    def find(self, album: Path) -> int:
        """Run art's find on *album* in this process, Deezer answered by a fake."""
        sources = self.root / "deezer-only.toml"
        sources.write_text(
            "".join(
                f"[{name}]\nenabled = {'true' if name == 'deezer' else 'false'}\n"
                for name in ta_sources_config.SOURCE_ORDER
            ),
            encoding="utf-8",
            newline="\n",
        )
        sources.chmod(0o600)
        fetch = af.FakeFetch(
            {
                fix_case.DEEZER: fix_case.deezer_reply(),
                fix_case.COVER_URL: af.jpeg_bytes(_FOUND_SIDE, _FOUND_SIDE),
            }
        )
        wiring = ta_modes.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: datetime.now(UTC),
            environ=self.env,
            fetch=fetch,
            run=lambda *_a: b"",
            which=lambda _n: None,
            version="0.0.0",
        )
        argv = ["--album", str(album), "--mode", "find", "--rules", str(self.rules)]
        with contextlib.redirect_stdout(io.StringIO()):
            return art.main(
                [*argv, "--sources", str(sources)], wiring=wiring, prog="art"
            )

    def pictures(self, name: str, album: Path, ran: Ran) -> dict[str, Path | None]:
        """The before and after the record of *name*'s run on *album* names."""
        assert ran.record is not None, ran.stdout
        path = album / ran.record
        record = json.loads(path.read_text(encoding="utf-8"))
        return recorded_pictures(self.manifest, name, record, path.parent)

    def test_use_cover_applies_the_proposal_find_wrote(self) -> None:
        album = self.root / "Bare Album"
        build_album(album)
        self.assertEqual(self.find(album), 0)
        self.assertTrue(_picture_files(self, album)["use-cover"])
        used = self.run_action("use-cover", album)
        self.assertEqual(used.code, 0, used.stdout)
        self.assertEqual(used.summary, "2 changed, 0 errors")
        self.assertEqual(used.values["undo_art"], "1")
        # The album had no cover, which the record says with a null, not a missing key.
        self.assertIsNone(self.pictures("use-cover", album, used)["before"])
        self.assertIsNotNone(self.pictures("use-cover", album, used)["after"])
        undone = self.run_action("undo-art", album)
        self.assertEqual(undone.code, 0, undone.stdout)
        self.assertIsNotNone(self.pictures("undo-art", album, undone)["before"])
        self.assertIsNone(self.pictures("undo-art", album, undone)["after"])

    def test_the_found_cover_is_not_offered_on_a_cover_needing_no_search(self) -> None:
        album = self.root / "Covered Album"
        build_album(album, jpeg((BIG_SIDE, BIG_SIDE)))
        fixed = self.run_action("run", album)
        self.assertEqual(
            offer(self.manifest, "use-cover", "run", fixed.values),
            self.manifest.actions["use-cover"].offer_reason,
        )


class NoCoverTest(AlbumCase):
    """The cover fixes say why they are grayed, with a cover and without one."""

    def grayed(self, album: Path) -> dict[str, str | None]:
        """Fix album on *album*, then the fixed row's cover fixes' offers on its row."""
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)
        return self.offers(fixed.values)

    def offers(self, values: Mapping[str, str]) -> dict[str, str | None]:
        """The fixed row's cover fixes' offers on a Fix album row with *values*."""
        return {
            name: offer(self.manifest, name, "run", values)
            for name in ("shrink", "square", "use-shared-cover")
        }

    def test_a_row_that_found_no_cover_says_there_is_none_to_change(self) -> None:
        album = self.root / "Coverless Album"
        build_album(album)
        self.assertEqual(
            self.grayed(album),
            {"shrink": NO_COVER, "square": NO_COVER, "use-shared-cover": NO_COVER},
        )

    def test_a_small_shared_cover_with_none_found_is_one_to_review(self) -> None:
        # One problem, one line and one count; and there is a cover, so no hover text
        # says there is none.
        album = self.root / "Small Album"
        small = jpeg((_SMALL_SIDE, _SMALL_SIDE))
        build_album(album, per_track=((small,), (), (small,)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)
        self.assertEqual(fixed.values["look"], "1", fixed.stdout)
        self.assertEqual(
            callouts_shown(self.manifest, "run", fixed.values, {}),
            [
                (
                    "review",
                    "Shared cover is below minimum size, and no better one was found",
                    None,
                )
            ],
        )
        self.assertEqual(
            self.offers(fixed.values),
            {
                "shrink": "The cover is within the size limit",
                "square": "The cover is square, or needs a crop choice",
                "use-shared-cover": "The shared cover is too small, and none was found",
            },
        )

    def test_one_small_cover_on_every_track_is_too_small_not_missing(self) -> None:
        album = self.root / "Small Same Album"
        build_album(album, jpeg((_SMALL_SIDE, _SMALL_SIDE)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.values["not_found"], "0", fixed.stdout)
        self.assertEqual(fixed.values["look"], "1", fixed.stdout)
        self.assertEqual(
            callouts_shown(self.manifest, "run", fixed.values, {}),
            [("review", _TOO_SMALL, None)],
        )
        self.assertEqual(
            self.offers(fixed.values),
            {
                "shrink": "The cover is within the size limit",
                "square": "The cover is square, or needs a crop choice",
                "use-shared-cover": "Every track has the same cover",
            },
        )

    def test_a_small_cover_off_square_shows_both_lines(self) -> None:
        album = self.root / "Small Off Square Album"
        build_album(album, jpeg((_SMALL_SIDE, _SMALL_SIDE + 1)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.values["look"], "2", fixed.stdout)
        assert fixed.record is not None, fixed.stdout
        record = json.loads((album / fixed.record).read_text(encoding="utf-8"))
        self.assertEqual(
            callouts_shown(self.manifest, "run", fixed.values, record),
            [
                (
                    "review",
                    "Optional: the cover is 1% off square. Square cover trims it",
                    "square",
                ),
                ("review", _TOO_SMALL, None),
            ],
        )

    def test_a_cover_within_the_limits_keeps_the_rules_own_reasons(self) -> None:
        album = self.root / "Fine Album"
        build_album(album, jpeg((_FOUND_SIDE, _FOUND_SIDE)))
        self.assertEqual(
            self.grayed(album),
            {
                "shrink": "The cover is within the size limit",
                "square": "The cover is square, or needs a crop choice",
                "use-shared-cover": "Every track has the same cover",
            },
        )


if __name__ == "__main__":  # pragma: no cover - the suite's direct entry point
    unittest.main()
