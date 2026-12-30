"""Tests for `identify_sweep` option forwarding and apply/find edge guards."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import tis_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ik_models  # noqa: E402 - follows tis_located bootstrap
import ti_config  # noqa: E402 - follows tis_located bootstrap
import ti_proposal  # noqa: E402 - follows tis_located bootstrap
import tis_apply  # noqa: E402 - follows tis_located bootstrap
import tis_find  # noqa: E402 - follows tis_located bootstrap

_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413
_MBID = "11111111-1111-1111-1111-111111111111"


class _NullLock:
    """No-op lock for in-process sweep tests."""

    def release(self) -> None:
        """Release the no-op lock."""


class IdentifySweepEdgeGuardsTest(unittest.TestCase):
    """Verify find-sweep option forwarding and apply-sweep edge handling."""

    def test_find_sweep_forwards_mbid_flag_and_compilation_artist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "lib"
            album = library / "Artist" / "Album"
            album.mkdir(parents=True)
            (album / "01.mp3").write_bytes(_AUDIO)
            rules = root / "rules.toml"
            rules.write_text(
                'schema = 1\n[naming]\ncompilation_artist = "Compilations"\n',
                encoding="utf-8",
                newline="\n",
            )
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Various Artists",
                is_compilation=True,
                tracks=(
                    ik_models.ReleaseTrack(
                        position=1, disc_number=1, title="One", artist="Track Artist"
                    ),
                ),
            )
            fake_result = ik_models.IdentifyResult(
                probes=(ik_models.TrackProbe(path="01.mp3"),),
                candidates=(rel,),
                auto_pick=rel,
            )
            seen_kwargs: dict[str, object] = {}
            real_build = ti_proposal.build_proposal

            def capture_build(
                *args: object, **kwargs: object
            ) -> ti_proposal.IdentifyProposal:
                seen_kwargs.update(kwargs)
                return real_build(*args, **kwargs)  # type: ignore[arg-type]

            wiring = tis_find.FindSweepWiring(
                acquire_lock=lambda _p: _NullLock(),
                now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
                version="1.0.0",
            )
            options = tis_find.FindSweepOptions(
                environ={"XDG_STATE_HOME": str(root / "state"), "HOME": str(root)},
                rules_path=rules,
                sleep=lambda _s: None,
            )
            settings = ti_config.IdentifySettings(write_musicbrainz_ids=False)
            with (
                mock.patch.object(
                    tis_find.identify_kit, "identify_album", return_value=fake_result
                ),
                mock.patch.object(
                    ti_proposal, "build_proposal", side_effect=capture_build
                ),
            ):
                tis_find.run_find_sweep(
                    library, settings, api_key=None, wiring=wiring, options=options
                )
            self.assertEqual(seen_kwargs.get("write_musicbrainz_ids"), False)
            self.assertEqual(seen_kwargs.get("compilation_artist"), "Compilations")

    def test_apply_sweep_skips_load_contact_and_does_not_sleep_before_ambiguous(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "lib"
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Artist",
                tracks=(
                    ik_models.ReleaseTrack(
                        position=1, disc_number=1, title="One", artist="Artist"
                    ),
                ),
            )
            for name, auto_pick in (("01_Clear", _MBID), ("02_Ambiguous", None)):
                album = library / "Band" / name
                album.mkdir(parents=True)
                (album / "01.mp3").write_bytes(_AUDIO)
                prop = ti_proposal.IdentifyProposal(
                    schema=1,
                    selected_index=0,
                    auto_pick_mbid=auto_pick,
                    degraded_reason=None,
                    candidates=(rel,),
                    probes=(ik_models.TrackProbe(path="01.mp3"),),
                    diffs=(),
                )
                ti_proposal.save_proposal(album, prop)
            sleeps: list[float] = []
            wiring = tis_apply.ApplySweepWiring(
                acquire_lock=lambda _p: _NullLock(),
                now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
                version="1.0.0",
                environ={"XDG_STATE_HOME": str(root / "state"), "HOME": str(root)},
                sleep=sleeps.append,
            )
            options = tis_apply.ApplySweepOptions(
                library=library,
                auto_apply=True,
                dry_run=True,
                pause_seconds=2.0,
            )
            with mock.patch.object(
                ti_config, "load_contact", side_effect=AssertionError("should not run")
            ):
                report = tis_apply.run_apply_sweep(options, wiring, lambda _s: None)
            self.assertEqual(len(report.visited), 1)
            self.assertEqual(report.skipped_ambiguous, 1)
            self.assertEqual(sleeps, [])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
