"""Option validation, dependency wiring, and mode dispatch for `tagsmith identify`.

Dispatches ``scan``, ``find``, ``apply``, ``undo``, ``prune``, and ``accept`` through an
injectable `Wiring` so tests run deterministically with no real network, `fpcalc`, or
user configuration state. Only ``find`` and ``apply --mbid`` reach the network.
"""

from __future__ import annotations

import argparse
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album
import ak_changed
import ak_exit
import ak_recorder
import ak_run_folders
import identify_kit
import ik_clients
import ik_probe
import run_lock
import ti_apply
import ti_config
import ti_proposal
import ti_report
import ti_undo
import ts_accept
import ts_prune
import ts_report
import ts_rules
import ts_undo_state
from ak_album import AcquireLock
from ti_proposal import IDENTIFY_LAYOUT
from ts_errors import TagsmithError

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_FIND: Final = "find"
MODE_APPLY: Final = "apply"
MODE_UNDO: Final = "undo"
MODE_PRUNE: Final = "prune"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (
    MODE_SCAN,
    MODE_FIND,
    MODE_APPLY,
    MODE_UNDO,
    MODE_PRUNE,
    MODE_ACCEPT,
)

#: Mode-specific options checked by `refuse_misplaced`.
_MODE_OPTIONS: Final = (
    ("rules", "--rules", (MODE_SCAN, MODE_FIND, MODE_APPLY)),
    ("sources", "--sources", (MODE_FIND,)),
    ("candidate", "--candidate", (MODE_APPLY,)),
    ("mbid", "--mbid", (MODE_FIND, MODE_APPLY)),
    ("dismiss", "--dismiss", (MODE_FIND,)),
    ("dry_run", "--dry-run", (MODE_APPLY, MODE_PRUNE, MODE_ACCEPT)),
    ("run_id", "--run-id", (MODE_UNDO,)),
    ("pending", "--pending", (MODE_UNDO,)),
    ("changed_list", "--changed-list", (MODE_APPLY, MODE_UNDO)),
    ("progress_lines", "--progress-lines", (MODE_APPLY, MODE_UNDO)),
)

Notice = Callable[[str], None]
WriteStdout = Callable[[str], None]


@dataclass(frozen=True)
class Wiring:
    """External seams injected into mode handlers for testing."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    version: str
    run_fn: ik_clients.RunFn | None = None
    fetch_fn: ik_clients.FetchFn | None = None
    sleep_fn: ik_clients.SleepFn | None = None
    which_fn: identify_kit.WhichFn | None = None
    albumsmith_secrets_path: Path | None = None


def project_version() -> str:
    """Read tagsmith's version from `pyproject.toml`."""
    manifest = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with manifest.open("rb") as handle:
        version: str = tomllib.load(handle)["project"]["version"]
    return version


def real_wiring() -> Wiring:
    """Return production `Wiring` using real locks, clock, environment, and network."""
    return Wiring(
        acquire_lock=run_lock.acquire,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
        version=project_version(),
    )


def _user_agent(wiring: Wiring, contact: str | None = None) -> str:
    """Build a MusicBrainz/AcoustID User-Agent identifying this TagSmith version."""
    return ti_config.user_agent(wiring.version, contact)


def _joined(modes: tuple[str, ...]) -> str:
    """Format mode tuples as prose: ``scan``, ``apply or undo``, ``scan, find, or apply``."""
    if len(modes) == 1:
        return modes[0]
    return f"{', '.join(modes[:-1])}{',' if len(modes) > 2 else ''} or {modes[-1]}"


def refuse_misplaced(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Reject flags that do not apply to `args.mode` or conflict with one another."""
    for name, flag, modes in _MODE_OPTIONS:
        if getattr(args, name) is not None and args.mode not in modes:
            parser.error(f"{flag} is only valid with --mode {_joined(modes)}")
    if args.changed_list is not None and args.dry_run:
        parser.error("--changed-list cannot be used with --dry-run")
    if args.pending and args.run_id is not None:
        parser.error("--pending cannot be given with --run-id")
    if args.progress_lines and args.json:
        parser.error("--progress-lines cannot be given with --json")
    if args.candidate is not None and args.mbid is not None:
        parser.error("--candidate cannot be given with --mbid")
    if args.dismiss and (args.mbid is not None or args.sources is not None):
        parser.error("--dismiss cannot be given with --mbid or --sources")


def _record_line_writer(write_stdout: WriteStdout) -> Callable[[str], None]:
    """Return a callback writing ``backup: .tagsmith-identify/<run-id>/`` to stdout."""

    def announce(run_id: str) -> None:
        write_stdout(f"{ak_recorder.record_line(IDENTIFY_LAYOUT, run_id)}\n")

    return announce


def _run_scan(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute read-only offline ``--mode scan``."""
    # Validate --rules when provided so config errors surface consistently across modes.
    _ = ti_config.load_identify_settings(args.rules, wiring.environ)
    album = ak_album.resolve_album(args.album)
    found = ak_album.discover_tracks(album, IDENTIFY_LAYOUT)
    allowed = frozenset(p.relative_to(album).as_posix() for p in found.tracks)
    probes = ti_proposal.probe_mp3_album(album, allowed_paths=allowed)
    consistent = ik_probe.album_has_consistent_mbids(probes)
    with ak_exit.report_writes():
        write_stdout(
            ti_report.format_scan(
                album,
                probes,
                has_consistent_mbids=consistent,
                json_out=bool(args.json),
                prog=prog,
            )
        )
    return ak_exit.EXIT_OK


def _run_find(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode find`` (or offline ``--mode find --dismiss``)."""
    album = ak_album.resolve_album(args.album)
    if args.dismiss:
        ak_run_folders.refuse_linked_run_folder(album, IDENTIFY_LAYOUT)
        dismissed = False
        if os.path.lexists(ti_proposal.proposal_dir(album)):
            with ak_album.album_lock(
                album, IDENTIFY_LAYOUT, acquire=wiring.acquire_lock
            ):
                dismissed = ti_proposal.clear_proposal(album)
        with ak_exit.report_writes():
            write_stdout(
                ti_report.format_dismiss(
                    album, dismissed=dismissed, json_out=bool(args.json), prog=prog
                )
            )
        return ak_exit.EXIT_OK

    ak_album.discover_tracks(album, IDENTIFY_LAYOUT)
    rules = ts_rules.load_rules(args.rules, wiring.environ)
    settings = ti_config.load_identify_settings(args.rules, wiring.environ)
    chosen_sources = ti_config.chosen_sources_path(args.sources, args.rules)
    api_key = ti_config.load_acoustid_key(
        chosen_sources,
        environ=wiring.environ,
        albumsmith_secrets_path=wiring.albumsmith_secrets_path,
    )
    contact = ti_config.load_contact(chosen_sources, environ=wiring.environ)
    try:
        result = identify_kit.identify_album(
            album,
            settings.to_identify_config(),
            user_agent=_user_agent(wiring, contact),
            mbid=args.mbid,
            api_key=api_key,
            extensions=frozenset({".mp3"}),
            run_fn=wiring.run_fn,
            fetch_fn=wiring.fetch_fn,
            sleep_fn=wiring.sleep_fn,
            which_fn=wiring.which_fn,
        )
    except (ValueError, ik_clients.IdentifyClientError) as err:
        raise TagsmithError(f"identify failed: {err}") from err

    proposal = ti_proposal.build_proposal(
        album,
        result,
        genre_policy=settings.genre_policy,
        write_musicbrainz_ids=settings.write_musicbrainz_ids,
        compilation_artist=rules.naming.compilation_artist,
    )
    with ak_album.album_lock(album, IDENTIFY_LAYOUT, acquire=wiring.acquire_lock):
        ti_proposal.save_proposal(album, proposal)
    with ak_exit.report_writes():
        write_stdout(
            ti_report.format_find(album, proposal, json_out=bool(args.json), prog=prog)
        )
    return ak_exit.EXIT_OK


def _run_apply(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode apply`` (or ``--dry-run``)."""
    rules = ts_rules.load_rules(args.rules, wiring.environ)
    settings = ti_config.load_identify_settings(args.rules, wiring.environ)
    contact = (
        None
        if args.mbid is None
        else ti_config.load_contact(
            ti_config.chosen_sources_path(None, args.rules), environ=wiring.environ
        )
    )
    seams = ti_apply.ApplyWiring(
        acquire_lock=wiring.acquire_lock,
        now=wiring.now,
        fetch_fn=wiring.fetch_fn,
        sleep_fn=wiring.sleep_fn,
        user_agent=_user_agent(wiring, contact),
    )
    progress_out = (
        (lambda line: write_stdout(f"{line}\n"))
        if args.progress_lines and not args.dry_run
        else None
    )
    report = ti_apply.apply_release(
        args.album,
        rules=rules,
        settings=settings,
        wiring=seams,
        dry_run=bool(args.dry_run),
        mbid=args.mbid,
        candidate_index=args.candidate,
        progress=None if args.dry_run else notice,
        progress_out=progress_out,
    )
    suffix = (
        ts_undo_state.undo_state_suffix(report.album, prog=prog, notice=notice)
        if args.progress_lines
        else ()
    )
    with ak_exit.report_writes():
        write_stdout(
            ti_report.format_apply(
                report, json_out=bool(args.json), prog=prog, counts_suffix=suffix
            )
        )
        if report.refusal is not None:
            notice(f"{prog}: refused: {report.refusal}")
            return ak_exit.EXIT_CANNOT_RUN
        written = ak_changed.write_changed_list(
            args.changed_list, lambda: report.changed_paths(report.album), notice
        )
        return ak_exit.report_exit(report, prog, written, notice)


def _run_undo(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode undo``: restore the newest, pending, or named identify run."""
    album = ak_album.resolve_album(args.album)
    announce = _record_line_writer(write_stdout) if args.progress_lines else None
    report = ti_undo.undo_identify(
        album,
        args.run_id,
        wiring.acquire_lock,
        pending=bool(args.pending),
        announce=announce,
    )
    suffix = (
        ts_undo_state.undo_state_suffix(album, prog=prog, notice=notice)
        if args.progress_lines
        else ()
    )
    with ak_exit.report_writes():
        written = ak_changed.write_changed_list(
            args.changed_list, lambda: report.changed_paths(album), notice
        )
        write_stdout(
            ti_report.format_undo(
                report,
                album=album,
                json_out=bool(args.json),
                prog=prog,
                counts_suffix=suffix,
            )
        )
        return ak_exit.report_exit(report, prog, written, notice)


def _run_prune(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode prune`` (or ``--dry-run``) over `.tagsmith-identify/`."""
    album = ak_album.resolve_album(args.album)
    report = ts_prune.prune_album(
        album,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        layout=IDENTIFY_LAYOUT,
    )
    with ak_exit.report_writes():
        text = (
            ts_report.format_prune_json(report, album=album)
            if args.json
            else ts_report.format_prune_text(report, album=album, prog=prog)
        )
        write_stdout(text)
    return ak_exit.EXIT_TRACK_ERRORS if report.errors else ak_exit.EXIT_OK


def _run_accept(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode accept`` (or ``--dry-run``) over `.tagsmith-identify/`."""
    album = ak_album.resolve_album(args.album)
    report = ts_accept.accept_album(
        album,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        environ=wiring.environ,
        now=wiring.now(),
        layout=IDENTIFY_LAYOUT,
    )
    with ak_exit.report_writes():
        write_stdout(
            ti_report.format_accept(
                report, album=album, json_out=bool(args.json), prog=prog
            )
        )
    if report.refused:
        return ak_exit.EXIT_CANNOT_RUN
    return ak_exit.EXIT_TRACK_ERRORS if report.error else ak_exit.EXIT_OK


_HANDLERS: Final[
    dict[
        str,
        Callable[[argparse.Namespace, Wiring, str, Notice, WriteStdout], int],
    ]
] = {
    MODE_SCAN: _run_scan,
    MODE_FIND: _run_find,
    MODE_APPLY: _run_apply,
    MODE_UNDO: _run_undo,
    MODE_PRUNE: _run_prune,
    MODE_ACCEPT: _run_accept,
}


def dispatch(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Dispatch the handler matching `args.mode` and return its exit code."""
    return _HANDLERS[args.mode](args, wiring, prog, notice, write_stdout)
