"""Deterministic `[0.0, 1.0]` candidate ranking and auto-pick logic for `identify_kit`.

Entry point assumptions: pure scoring logic over `ik_models`.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from typing import Final

from ik_models import IdentifyConfig, ReleaseCandidate, TrackProbe

#: Duration tolerance (seconds) treated as an exact per-track match.
DURATION_EXACT_TOLERANCE_SECONDS: Final[float] = 5.0
#: Duration delta (seconds) at which per-track duration similarity reaches zero.
DURATION_ZERO_SECONDS: Final[float] = 15.0

#: Tie-breaker bonus caps (country + format = 0.05 max).
_COUNTRY_BONUS_MAX: Final[float] = 0.03
_FORMAT_BONUS_MAX: Final[float] = 0.02

#: Regex stripping non-alphanumeric characters for tag similarity comparison.
_NON_ALNUM_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")


def _normalize_text(text: str) -> str:
    """Normalize *text* to lowercase space-separated alphanumeric tokens."""
    return _NON_ALNUM_RE.sub(" ", text.lower()).strip()


def _text_similarity(left: str, right: str) -> float:
    """Return normalized string similarity in `[0.0, 1.0]`."""
    norm_l = _normalize_text(left)
    norm_r = _normalize_text(right)
    if not norm_l or not norm_r:
        return 0.0
    return difflib.SequenceMatcher(None, norm_l, norm_r).ratio()


def _majority_value(values: Sequence[str]) -> str:
    """Return the most common non-empty string in *values* (deterministic tie-break)."""
    cleaned = [val.strip() for val in values if val.strip()]
    if not cleaned:
        return ""
    counts = Counter(cleaned)
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]


def _score_acoustid(
    candidate: ReleaseCandidate,
    acoustid_recording_ids: Mapping[str, AbstractSet[str]],
) -> tuple[float, str] | None:
    """Return `(ratio, reason)` for AcoustID recording agreement, or `None`."""
    non_empty = [ids for ids in acoustid_recording_ids.values() if ids]
    if not non_empty:
        return None
    cand_recordings = {
        track.recording_id.lower() for track in candidate.tracks if track.recording_id
    }
    if not cand_recordings:
        return 0.0, f"AcoustID 0/{len(non_empty)} tracks matched"
    matched = sum(
        1 for ids in non_empty if any(rid.lower() in cand_recordings for rid in ids)
    )
    ratio = matched / len(non_empty)
    return ratio, f"AcoustID {matched}/{len(non_empty)} tracks matched"


def _score_track_count(
    probe_count: int, candidate: ReleaseCandidate
) -> tuple[float, str]:
    """Score track-count agreement between local probes and *candidate*."""
    cand_count = candidate.track_count or len(candidate.tracks)
    if probe_count == 0 or cand_count == 0:
        return 0.0, f"track count unknown ({probe_count} vs {cand_count})"
    diff = abs(probe_count - cand_count)
    if diff == 0:
        return 1.0, f"exact track count ({probe_count})"
    if diff == 1:
        return 0.5, f"track count off by 1 ({probe_count} vs {cand_count})"
    if diff == 2:
        return 0.25, f"track count off by 2 ({probe_count} vs {cand_count})"
    return 0.0, f"track count mismatch ({probe_count} vs {cand_count})"


def _score_durations(
    probes: Sequence[TrackProbe], candidate: ReleaseCandidate
) -> tuple[float, str]:
    """Score pairwise per-track duration agreement within +-5 s tolerance."""
    pair_scores: list[float] = []
    for probe, track in zip(probes, candidate.tracks, strict=False):
        if probe.duration_seconds is None or track.duration_seconds is None:
            continue
        delta = abs(probe.duration_seconds - track.duration_seconds)
        if delta <= DURATION_EXACT_TOLERANCE_SECONDS:
            pair_scores.append(1.0)
        elif delta < DURATION_ZERO_SECONDS:
            span = DURATION_ZERO_SECONDS - DURATION_EXACT_TOLERANCE_SECONDS
            pair_scores.append(1.0 - (delta - DURATION_EXACT_TOLERANCE_SECONDS) / span)
        else:
            pair_scores.append(0.0)
    if not pair_scores:
        return 0.5, "no comparable track durations"
    avg = sum(pair_scores) / len(pair_scores)
    return avg, f"duration match {avg:.2f} ({len(pair_scores)} tracks)"


def _score_tags(
    probes: Sequence[TrackProbe], candidate: ReleaseCandidate
) -> tuple[float, str]:
    """Score existing artist and album tag similarity against *candidate*."""
    artist = _majority_value([p.artist for p in probes])
    album = _majority_value([p.album for p in probes])
    parts: list[float] = []
    if artist:
        parts.append(_text_similarity(artist, candidate.artist))
    if album:
        parts.append(_text_similarity(album, candidate.title))
    if not parts:
        return 0.0, "no local artist/album tags"
    avg = sum(parts) / len(parts)
    return avg, f"tag similarity {avg:.2f}"


def _preference_bonus(value: str, preferred: Sequence[str], max_bonus: float) -> float:
    """Return a small rank-weighted bonus when *value* matches *preferred*."""
    if not value or not preferred:
        return 0.0
    lowered = value.strip().lower()
    total = len(preferred)
    for idx, pref in enumerate(preferred):
        if lowered == pref.strip().lower():
            return max_bonus * ((total - idx) / total)
    return 0.0


def rank_candidates(
    probes: Sequence[TrackProbe],
    candidates: Sequence[ReleaseCandidate],
    acoustid_recording_ids: Mapping[str, AbstractSet[str]],
    cfg: IdentifyConfig,
) -> list[ReleaseCandidate]:
    """Score and deterministically rank *candidates* in `[0.0, 1.0]`.

    Combines AcoustID recording agreement (when available), track-count match,
    per-track duration delta (within +-5 s), existing artist/album tag similarity,
    official release status, and `preferred_countries` / `preferred_formats`
    tie-breakers.
    """
    if not candidates:
        return []

    scored: list[ReleaseCandidate] = []
    for cand in candidates:
        reasons: list[str] = []
        acoustid_match = _score_acoustid(cand, acoustid_recording_ids)
        tc_score, tc_reason = _score_track_count(len(probes), cand)
        dur_score, dur_reason = _score_durations(probes, cand)
        tag_score, tag_reason = _score_tags(probes, cand)
        official_score = 1.0 if cand.status.strip().lower() == "official" else 0.0

        if acoustid_match is not None:
            acoustid_score, acoustid_reason = acoustid_match
            raw = (
                0.40 * acoustid_score
                + 0.20 * tc_score
                + 0.20 * dur_score
                + 0.10 * tag_score
                + 0.05 * official_score
            )
            reasons.append(acoustid_reason)
        else:
            raw = (
                0.30 * tc_score
                + 0.35 * dur_score
                + 0.25 * tag_score
                + 0.05 * official_score
            )

        reasons.extend((tc_reason, dur_reason, tag_reason))
        if official_score > 0.0:
            reasons.append("official release")

        country_bonus = _preference_bonus(
            cand.country, cfg.preferred_countries, _COUNTRY_BONUS_MAX
        )
        if country_bonus > 0.0:
            raw += country_bonus
            reasons.append(f"preferred country ({cand.country})")

        format_bonus = _preference_bonus(
            cand.media_format, cfg.preferred_formats, _FORMAT_BONUS_MAX
        )
        if format_bonus > 0.0:
            raw += format_bonus
            reasons.append(f"preferred format ({cand.media_format})")

        clamped = round(min(1.0, max(0.0, raw)), 4)
        scored.append(replace(cand, score=clamped, reasons=tuple(reasons)))

    return sorted(scored, key=lambda item: (-item.score, item.mbid))


def choose_auto_pick(
    ranked: Sequence[ReleaseCandidate],
    cfg: IdentifyConfig,
) -> ReleaseCandidate | None:
    """Return the top candidate when it clears `auto_pick_min_score` and `auto_pick_margin`."""
    if not ranked:
        return None
    top = ranked[0]
    if top.score < cfg.auto_pick_min_score:
        return None
    if len(ranked) == 1:
        return top
    second = ranked[1]
    if (top.score - second.score) >= cfg.auto_pick_margin:
        return top
    return None
