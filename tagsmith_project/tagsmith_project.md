# tagsmith_project

The project's own manifest reader, shared by every tool: the project's version and the
folders of the shared libraries the tools import. It is a library with no command line
and imports nothing outside the standard library, because it runs before any shared
library can be imported.

`src/` holds the helpers the tools share. Importing `tagsmith_project` puts it on
`sys.path`, so a tool imports them by bare name after the bootstrap below. They import
nothing from any tool, and nothing outside the standard library.

## Where the shared libraries come from

The project's `pyproject.toml` names each shared library folder under
`[tool.tagsmith] shared_libraries`, in the order they go on `sys.path`, each path
relative to that `pyproject.toml`'s own folder, never to the working folder.

Every entry file puts this folder first on `sys.path` from its own `__file__` at one
fixed depth, moving it there if already present behind another folder so no same-named
module can stand in for this one, then imports this module and calls
`add_shared_libraries()`:

```python
_PROJECT_DIR = Path(__file__).resolve().parents[1]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]
import tagsmith_project

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")
```

Private modules under `album/src/` import `ts_located`, which runs the same bootstrap
once (raising on failure) and imports `album_kit` so bare `ak_*` imports resolve.

**Why a list, not a search.** Walking upward can match an unrelated folder above the
checkout and depends on repository markers that a copy may lack. Only the folders listed
in `pyproject.toml` are appended to `sys.path`, once each, and every library's origin is
verified before any is imported so a same-named module earlier on `sys.path`
(`PYTHONPATH`, site-packages, or the script's own folder) fails by name rather than
shadowing the real library.

## How it fails

Every entry is checked before any is added. Failures raise `SharedLibraryError` (an
`ImportError`), naming the problem, the key, and the `pyproject.toml`:

| Problem | Message |
| --- | --- |
| Unreadable, missing, malformed, or non-UTF-8 manifest | `cannot read [tool.tagsmith] shared_libraries from <file>: ...` |
| Missing key or non-list value | `<file> names no [tool.tagsmith] shared_libraries list` |
| Non-string or blank entry | `... <entry> is not a folder path` |
| Absolute path entry | `... <entry> is absolute; name each folder relative to the pyproject.toml's own folder` |
| Missing folder or `<name>.py` | `shared library '<entry>' is missing: no <name>.py in <folder> (...)` |
| Shadowed by another file on `sys.path` or already loaded | `shared library '<name>' would load from <file>, not from <folder> (...): a same-named module earlier on sys.path shadows it` |
| Built-in or namespace package shadowing the library | `shared library '<name>' would load with no file, as a built-in or namespace module, ...` |
| Shadowed sibling tool module (`confirm_from`) | `sibling tool module '<name>' would load from <file>, not from <folder> (...)` |

With `exit_on_failure=True`, the error is printed to stderr after the script's name with
non-printable characters escaped, and the process exits `2`.

## Friendly change lines (`src/ts_changes.py`)

`album`, `art`, and `fix` record what a run changed as ID3 frame keys, `repr`-quoted
values, and terse notices. `ts_changes` words those for a person:

| Name | What it does |
| --- | --- |
| `FRAME_LABELS` | ID3 frame ID to friendly label; a frame not in it is shown by its key. |
| `format_tag_changes(removed_frames, char_changes, consistency_changes, renamed_to=None)` | One line per tag change of an album apply. |
| `format_art_changes(consistency_changes)` | One line per art change of an art apply. |
| `format_off_square(width, height)` | `"1%"` or `"<1%"` off square, rounded half up; `None` when square or not a size. |

| Recorded | Friendly line |
| --- | --- |
| removed frame `TENC` | `Removed Encoded by` |
| removed frame `COMM:eng:iTunNORM` | `Removed Comment (iTunNORM)` |
| `TIT2: 'creature' -> 'Creature'` | `Title: "creature" → "Creature"` |
| `TSOP: 'a' -> 'b'` | `TSOP: "a" → "b"` |
| `TCMP: removed (was '0')` | `Compilation: removed (was "0")` |
| `TYER: removed` | `Year: removed (old TYER frame)` |
| `ID3v2.3 -> ID3v2.4` | `ID3v2.3 → ID3v2.4` |
| `renamed to <folder>/<file>` | `Renamed to <file>` |
| `metadata stripped` | `cover metadata stripped` |
| `removed 2 extra picture(s)` | `removed 2 extra cover(s)` |

`TYER` has its own line because `TDRC` shares its label: the fix removes `TYER` only once
`TDRC` holds the year, and a bare `Year: removed` would say the year was lost. A string no
rule recognizes, such as a refused rename, is kept as recorded. An unprintable character
is spelled as its escape, so every line stays one line.

## API

| Name | What it is |
| --- | --- |
| `PROJECT_ROOT`, `PROJECT_CONFIG` | The project root (this folder's parent) and its `pyproject.toml`. |
| `SRC_DIR` | The shared helpers' folder, put on `sys.path` on import. |
| `UNKNOWN_VERSION` | `"unknown"`. |
| `CONFIG_KEY` | `"[tool.tagsmith] shared_libraries"`. |
| `project_version(config=PROJECT_CONFIG)` | `[project].version` from `config` (file or project root), or `UNKNOWN_VERSION`. |
| `shared_library_folders(config=PROJECT_CONFIG)` | Resolved shared library folders in manifest order; raises `SharedLibraryError`. |
| `add_shared_libraries(config=PROJECT_CONFIG, search_path=None, *, exit_on_failure=False)` | Appends missing folders to `search_path` (`sys.path` when `None`), verifies each module's origin, and returns the resolved folders. |
| `confirm_from(name, folder, *, search_path=None, exit_on_failure=False)` | Fails unless sibling module `name` loads from `folder`. |
| `exit_with(error)` | Prints escaped error to stderr and exits `EXIT_CANNOT_LOCATE` (`2`). |
| `EXIT_CANNOT_LOCATE` | `2`, the exit code used by `exit_on_failure`. |
| `SharedLibraryError` | `ImportError` subclass raised on any locator or shadowing failure. |

## Tests

Run the suite as a script from anywhere:

```bash
python tagsmith_project/test_tagsmith_project.py
```
