"""identify_kit: shared AcoustID, fpcalc, and MusicBrainz release identification library.

Importing this module puts ``src/`` and the sibling utilities (``bounded_run``,
``bounded_fetch``) on ``sys.path`` via a portable upward search that resolves both
monorepo (``<repo>/utilities/<name>/``) and flattened export (``<root>/<name>/``)
layouts. It has no command line of its own. See ``identify_kit.md``.

Entry point assumptions: imported only, with this folder on ``sys.path``.
"""

from __future__ import annotations

import shutil
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

#: The kit's private modules folder, beside this file.
SRC_DIR: Final = Path(__file__).resolve().parent / "src"

#: Sibling utilities resolved relative to this file in monorepo or export layouts.
_LIBRARIES: Final = ("bounded_run", "bounded_fetch")
#: Cap upward search so a misplaced file cannot walk out to unrelated ancestors.
_MAX_ANCESTOR_DEPTH: Final = 4


def _sibling_library_dirs(start: Path) -> list[str]:
    """Return the nearest directory for each sibling utility above *start*."""
    return [
        nearest
        for name in _LIBRARIES
        for nearest in [
            str(folder)
            for ancestor in start.parents[:_MAX_ANCESTOR_DEPTH]
            for folder in (ancestor / "utilities" / name, ancestor / name)
            if (folder / f"{name}.py").is_file()
        ][:1]
    ]


sys.path += [] if str(SRC_DIR) in sys.path else [str(SRC_DIR)]
sys.path += [
    folder
    for folder in _sibling_library_dirs(Path(__file__).resolve())
    if folder not in sys.path
]

# Re-exported modules follow the sys.path bootstrap above.
import ik_clients as ik_clients  # noqa: E402
import ik_models as ik_models  # noqa: E402
import ik_parse as ik_parse  # noqa: E402
import ik_probe as ik_probe  # noqa: E402
import ik_ranker as ik_ranker  # noqa: E402

#: Maximum candidate releases hydrated with full MusicBrainz metadata per album.
MAX_HYDRATE_CANDIDATES: Final[int] = 5
#: Degraded-mode reason recorded when no AcoustID API key is configured.
REASON_NO_API_KEY: Final[str] = "no AcoustID API key configured"
#: Degraded-mode reason recorded when `fpcalc` is not installed on PATH.
REASON_NO_FPCALC: Final[str] = "fpcalc not installed"

#: Injectable `shutil.which` seam for deterministic `fpcalc` presence tests.
WhichFn = Callable[[str], str | None]


def _majority_tag(values: Sequence[str]) -> str:
    """Return the most frequent non-empty tag value (deterministic tie-break)."""
    cleaned = [val.strip() for val in values if val.strip()]
    if not cleaned:
        return ""
    counts = Counter(cleaned)
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]


def _infer_artist_album_from_folder(album_dir: Path) -> tuple[str, str]:
    """Infer `(artist, album)` from `Artist - Album` or `<Artist>/<Album>` folders."""
    leaf = album_dir.name.strip()
    if " - " in leaf:
        artist_part, album_part = leaf.split(" - ", maxsplit=1)
        return artist_part.strip(), album_part.strip()
    parent = album_dir.parent.name.strip() if album_dir.parent != album_dir else ""
    if parent and leaf:
        return parent, leaf
    return "", leaf


def _collect_acoustid_evidence(
    album_dir: Path,
    probes: Sequence[ik_models.TrackProbe],
    api_key: str | None,
    *,
    user_agent: str,
    run_fn: ik_clients.RunFn | None,
    fetch_fn: ik_clients.FetchFn | None,
    which_fn: WhichFn | None,
) -> tuple[dict[str, frozenset[str]], list[str], str | None]:
    """Run `fpcalc` + AcoustID and return `(recording_map, top_mbids, degraded_reason)`."""
    if not api_key:
        return {}, [], REASON_NO_API_KEY
    which = shutil.which if which_fn is None else which_fn
    if which("fpcalc") is None:
        return {}, [], REASON_NO_FPCALC

    recording_map: dict[str, frozenset[str]] = {}
    release_votes: Counter[str] = Counter()
    for probe in probes:
        try:
            fp = ik_clients.run_fpcalc(album_dir / probe.path, run_fn=run_fn)
        except ik_clients.IdentifyClientError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                return {}, [], REASON_NO_FPCALC
            raise
        match = ik_clients.lookup_acoustid(
            fp, api_key, fetch_fn=fetch_fn, user_agent=user_agent
        )
        recording_map[probe.path] = match.recording_ids
        for rel_id in match.release_ids:
            release_votes[rel_id] += 1

    top_mbids = [
        rel_id
        for rel_id, _ in sorted(
            release_votes.items(), key=lambda pair: (-pair[1], pair[0])
        )[:MAX_HYDRATE_CANDIDATES]
    ]
    return recording_map, top_mbids, None


def _merge_candidate_mbids(
    acoustid_mbids: Sequence[str],
    search_mbids: Sequence[str],
) -> list[str]:
    """Merge AcoustID and search MBIDs without duplicates, capped at `MAX_HYDRATE_CANDIDATES`."""
    merged: list[str] = []
    seen: set[str] = set()
    for candidate_mbid in (*acoustid_mbids, *search_mbids):
        if candidate_mbid not in seen:
            seen.add(candidate_mbid)
            merged.append(candidate_mbid)
        if len(merged) >= MAX_HYDRATE_CANDIDATES:
            break
    return merged


def identify_album(
    album_dir: Path,
    cfg: ik_models.IdentifyConfig,
    *,
    user_agent: str,
    mbid: str | None = None,
    api_key: str | None = None,
    pacer: ik_clients.MusicBrainzPacer | None = None,
    extensions: frozenset[str] | None = None,
    run_fn: ik_clients.RunFn | None = None,
    fetch_fn: ik_clients.FetchFn | None = None,
    sleep_fn: ik_clients.SleepFn | None = None,
    which_fn: WhichFn | None = None,
) -> ik_models.IdentifyResult:
    """Identify the MusicBrainz release for *album_dir* and return ranked candidates."""
    probes = tuple(ik_probe.probe_album(album_dir, extensions=extensions))
    active_pacer = (
        pacer
        if pacer is not None
        else (
            ik_clients.MusicBrainzPacer(sleep_fn=sleep_fn)
            if sleep_fn is not None
            else ik_clients.MusicBrainzPacer()
        )
    )

    if mbid is not None:
        release = ik_clients.fetch_musicbrainz_release(
            mbid,
            user_agent=user_agent,
            pacer=active_pacer,
            fetch_fn=fetch_fn,
            sleep_fn=sleep_fn,
        )
        ranked = ik_ranker.rank_candidates(probes, [release], {}, cfg)
        auto_pick = ik_ranker.choose_auto_pick(ranked, cfg)
        return ik_models.IdentifyResult(
            probes=probes,
            candidates=tuple(ranked),
            auto_pick=auto_pick,
            degraded_reason=None,
        )

    acoustid_map, acoustid_mbids, degraded_reason = _collect_acoustid_evidence(
        album_dir,
        probes,
        api_key,
        user_agent=user_agent,
        run_fn=run_fn,
        fetch_fn=fetch_fn,
        which_fn=which_fn,
    )
    artist = _majority_tag([probe.artist for probe in probes])
    album = _majority_tag([probe.album for probe in probes])
    if not artist and not album and not acoustid_mbids:
        artist, album = _infer_artist_album_from_folder(album_dir)
    need_search = len(acoustid_mbids) < MAX_HYDRATE_CANDIDATES and bool(artist or album)
    search_mbids = (
        ik_clients.search_musicbrainz_releases(
            artist,
            album,
            len(probes),
            user_agent=user_agent,
            pacer=active_pacer,
            fetch_fn=fetch_fn,
            sleep_fn=sleep_fn,
        )
        if need_search
        else []
    )
    candidate_mbids = _merge_candidate_mbids(acoustid_mbids, search_mbids)
    hydrated: list[ik_models.ReleaseCandidate] = []
    for candidate_mbid in candidate_mbids:
        try:
            hydrated.append(
                ik_clients.fetch_musicbrainz_release(
                    candidate_mbid,
                    user_agent=user_agent,
                    pacer=active_pacer,
                    fetch_fn=fetch_fn,
                    sleep_fn=sleep_fn,
                )
            )
        except ik_clients.IdentifyClientError:
            continue
    ranked = ik_ranker.rank_candidates(probes, hydrated, acoustid_map, cfg)
    auto_pick = ik_ranker.choose_auto_pick(ranked, cfg)
    return ik_models.IdentifyResult(
        probes=probes,
        candidates=tuple(ranked),
        auto_pick=auto_pick,
        degraded_reason=degraded_reason,
    )


__all__ = [
    "ik_models",
    "ik_parse",
    "ik_clients",
    "ik_ranker",
    "ik_probe",
    "identify_album",
    "MAX_HYDRATE_CANDIDATES",
    "REASON_NO_API_KEY",
    "REASON_NO_FPCALC",
    "WhichFn",
]
