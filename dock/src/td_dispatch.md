# td_dispatch

Internal helper invoked by `dock.py` for the manifest's item actions (`run`, `undo-art`,
`undo-tags`, `shrink`, `square`, `use-shared-cover`, `choose-cover`, `scan-album`,
`find-cover`, `use-track-cover`, `undo-track-tags`, `prune-backups`, `clear-backups`,
`health-scan-album`, `health-gain-album`, `health-undo-gain-album`, `health-genres-album`,
`health-undo-genres-album`, `identify-album`, `review-identify`, `undo-identify`,
`use-cover`, `use-cover-center`, `use-cover-split`, `choose-cover-center`,
`choose-cover-split`, `square-center`, and `square-split`) and global toolbar actions
(`sweep`, `art-sweep`, `art-sweep-find`, `scan-library-tags`, `scan-library-art`,
`restart-sweep`, `restart-art-sweep`, `clear-library-backups`, `identify-scan-library`,
`identify-find-library`, `review-identify-library`, `identify-auto-apply`,
`identify-restart-sweep`, `health-scan-library`, `health-gain-library`,
`health-genres-library`, and `edit-rules`).
Translates each dropped album folder into the matching `tagsmith.py` command (delegating
compound JSON-summarizing actions to `td_compound.py`, read-only/track-scoped helpers
to `td_scan.py`, health actions to `td_health.py`, and identify actions to
`td_identify_dispatch.py` / `td_identify_server.py`), dispatches the library actions
and visual `rules.toml` editor, and optionally runs `tag_refresh` after tags, cover art,
identify applies/undos, or gain/genres are written or restored.

## Arguments

| Option | Required | Meaning |
| --- | --- | --- |
| `--dispatch` | Yes | Action to dispatch: any item or global action listed above. |
| `--item` | Item actions only | Dropped album folder path. Refused on global actions. |
| `--file` | `choose-cover`, `use-track-cover`, `undo-track-tags` | Chosen local cover image or `.mp3` track path. Refused on all other actions. |
| `--library` | No | Music library folder used by library actions (ignored on item actions). |
| `--rules` | No | Optional `rules.toml` path used by `edit-rules`, `review-identify`, and `review-identify-library`. |
| `--auto-tag-refresh` | No | Automatically run `tag_refresh` on changed tracks after write-performing item actions (including `health-undo-genres-album`, `undo-identify`, and `review-identify`), `sweep`, `art-sweep`, `restart-sweep`, `restart-art-sweep`, `identify-auto-apply`, `review-identify-library`, `health-gain-library`, or `health-genres-library`. |

## Stop

The Dock's Stop sends `SIGINT` to the whole process group. When nothing runs afterward,
this process is replaced by `tagsmith.py`, which hears it directly. With `tag_refresh` on,
`tagsmith.py` runs as a child: this process outlives the signal, waits for the child to
record where it stopped, and returns its exit code. On macOS and Linux, the child begins its
program only once this process is back from the fork and has said that no Stop came, so a
Stop that has reached this process by then ends the job. This process never sends a running
child a Stop itself, to spare it a second one. One narrow gap remains: a Stop whose sender
listed the group just before the child joined it, but which reaches this process only after
it has let the child go, is missed by the child.
