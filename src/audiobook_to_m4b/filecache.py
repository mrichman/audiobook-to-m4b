"""Results that take reading a whole file, remembered between runs.

Planning a book sums every packet of each file it will copy, and finding
chapters by silence decodes every file. A --dry-run followed by the real run,
or a book tried again after a failure, would do both twice. The results are
kept in STATE_DIR/media.json by path, with the file's size and modification
time: a file that changed is read again.

Values are collected in memory and written when planning ends (save()),
through update_json, so runs at the same time keep each other's entries.
"""

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from .constants import STATE_DIR
from .state import read_json, update_json

_lock = threading.Lock()
_loaded: dict[Path, dict[str, Any]] = {}  # by cache file: tests each have their own
_fresh: dict[Path, dict[str, Any]] = {}


def cache_file() -> Path:
    return STATE_DIR.expanduser() / "media.json"


def _stamp(path: Path) -> tuple[str, list[int]]:
    st = path.stat()
    return str(path.resolve()), [st.st_size, st.st_mtime_ns]


def remembered[T](path: Path, what: str, compute: Callable[[], T]) -> T:
    """compute()'s result for this file, from an earlier run if the file is
    unchanged since. A result of None (ffprobe failed) isn't kept."""
    try:
        key, stamp = _stamp(path)
    except OSError:
        return compute()
    where = cache_file()
    with _lock:
        if where not in _loaded:
            _loaded[where] = read_json(where)
        entry = _loaded[where].get(key)
        if isinstance(entry, dict):
            entry = cast("dict[str, Any]", entry)
            if entry.get("stamp") == stamp and what in entry:
                return cast("T", entry[what])
    value = compute()
    if value is None:
        return value
    with _lock:
        entry = _loaded[where].get(key)
        if not (isinstance(entry, dict) and cast("dict[str, Any]", entry).get("stamp") == stamp):
            entry = {"stamp": stamp}
        entry = cast("dict[str, Any]", entry)
        entry[what] = value
        _loaded[where][key] = entry
        _fresh.setdefault(where, {})[key] = entry
    return value


def save() -> None:
    """Write this run's new results beside what other runs saved."""
    with _lock:
        pending = {where: dict(entries) for where, entries in _fresh.items() if entries}
        _fresh.clear()
    for where, entries in pending.items():
        update_json(where, lambda data, e=entries: data.update(e))
