"""The art apply sweep: the tag sweep's loop, run with the art half's pieces.

`ts_sweep_run.run_apply_sweep` takes the half-specific parts as a `SweepKind`: the run
folder layout, the rules loader, the clean-album test, the child command line, and the
ledger. This module supplies art's, so both halves share one loop, ledger codec,
manifest tally, and report. The sweep applies only picture-unchanged fixes; picture
choices stay per album, so the child never gets `--cover`, `--square`, or
`--shrink`.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Final

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path
import ta_modes
import ta_plan
import ta_plan_fixes
import ta_read
import ta_rules
import ta_scan
import ta_strip
import tas_child
import tas_ledger
import ts_sweep_run
from ak_errors import AlbumKitError
from ta_layout import ART_LAYOUT
from ta_rules import ArtRules
from ta_types import ArtError, RunTool, Which
from ts_errors import TagsmithError
from ts_sweep_run import (
    ApplySweepOptions,
    ApplySweepReport,
    RulesLike,
    SweepKind,
    SweepWiring,
)

#: The words `strip_or_keep` puts in a note when a strip could not run.
STRIP_SKIPPED: Final = ta_plan_fixes.STRIP_SKIPPED

#: A plan, or None when the album could not be read.
_Plan = ta_plan.ApplyPlan | None


def _plan_fixes(album: Path, rules: ArtRules, run: RunTool, which: Which) -> _Plan:
    """The picture-unchanged plan for *album*, or None when it cannot be read."""
    try:
        scan = ta_scan.scan_art(ta_read.read_album(album, rules.sidecar_name), rules)
        return ta_plan.plan_apply(
            scan, rules, ta_plan.ApplyOptions(), proposal=None, run=run, which=which
        )
    except (ArtError, TagsmithError, AlbumKitError, OSError):
        return None


def _needs_fix(plan: _Plan) -> bool:
    """True when *plan* writes something, or the album could not be read."""
    return plan is None or plan.needs_change


def _skipped_strips(plan: _Plan) -> str | None:
    """Why a strip was skipped in *plan* (so the album is not done), else None."""
    skipped = [n for n in (plan.notes if plan else ()) if STRIP_SKIPPED in n]
    return "; ".join(skipped) or None


def album_needs_fix(album: Path, rules: ArtRules, run: RunTool, which: Which) -> bool:
    """True when `art.py --mode apply` would write something to *album* (or on error).

    Plans the picture-unchanged fixes in-process, so a clean album costs the sweep no
    child and no `.tagsmith-art/` folder. Any read error returns True so the child
    handles and records the failure explicitly.
    """
    return _needs_fix(_plan_fixes(album, rules, run, which))


class _Planner:
    """Plans each album once per visit, for both of the loop's questions.

    The loop asks whether an album needs a change, then why it is held back, and asks
    the second again after the child runs; each would re-plan it, and a plan runs
    `jpegtran` once per strip. The last album's plan is kept and reused instead. Reusing
    the plan from before the child ran is right after it: the child has the same
    `jpegtran` (or lack of it), so a strip skipped before is skipped by the child too.
    """

    def __init__(self, run: RunTool, which: Which) -> None:
        """Plan with *run* and *which* for `jpegtran`."""
        self._run, self._which = run, which
        self._last: tuple[Path, RulesLike, _Plan] | None = None

    def plan(self, album: Path, rules: RulesLike) -> _Plan:
        """*album*'s plan, made once and kept until another album is asked about."""
        assert isinstance(rules, ArtRules)  # load_art_rules is this kind's only loader
        if self._last is None or self._last[:2] != (album, rules):
            self._last = (
                album,
                rules,
                _plan_fixes(album, rules, self._run, self._which),
            )
        return self._last[2]

    def needs_change(self, album: Path, rules: RulesLike) -> bool:
        """`album_needs_fix` for the loop, from the kept plan."""
        return _needs_fix(self.plan(album, rules))

    def held_back(self, album: Path, rules: RulesLike) -> str | None:
        """Why a strip was skipped in the kept plan (the album is not done), or None."""
        return _skipped_strips(self.plan(album, rules))


def art_kind(run: RunTool, which: Which) -> SweepKind:
    """The art half's `SweepKind`, planning with *run* and *which* for `jpegtran`."""
    planner = _Planner(run, which)
    return SweepKind(
        layout=ART_LAYOUT,
        load_rules=ta_rules.load_art_rules,
        needs_change=planner.needs_change,
        held_back=planner.held_back,
        build_argv=tas_child.build_art_argv,
        ledger_path=tas_ledger.ledger_path,
    )


def run_apply_sweep(
    options: ApplySweepOptions,
    wiring: SweepWiring,
    progress: Callable[[str], None],
    *,
    run: RunTool = ta_strip.real_run,
    which: Which = shutil.which,
) -> ApplySweepReport:
    """Run one paced, resumable art apply sweep across `options.library`."""
    if which("jpegtran") is None:
        progress(
            "warning: jpegtran is not installed, so JPEG strips are skipped and "
            f"those albums are not recorded clean; {ta_modes.JPEGTRAN_HINT}"
        )
    return ts_sweep_run.run_apply_sweep(options, wiring, progress, art_kind(run, which))
