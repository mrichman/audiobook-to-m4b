"""JSON files in STATE_DIR that runs at the same time share.

The record of failed books (failed.json), the Audible lookup cache
(lookups.json) and the --deep results (deep.json) are each read when a run
starts. Runs on different folders may run at once (runlock.py), so a run that
wrote back everything it read would drop what another added in between. Each
run instead changes only its own entries, in update_json(): under a lock the
others wait for, it reads the file again, applies the change and writes it.
"""

import fcntl
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast


def read_json(path: Path) -> dict[str, Any]:
    """What path holds: {} if it's missing, damaged or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return cast("dict[str, Any]", data) if isinstance(data, dict) else {}


def update_json(path: Path, change: Callable[[dict[str, Any]], object], **dump: Any) -> None:
    """Apply change to what path holds now and write the result back (with
    json.dumps options dump), while other runs updating it wait."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # let go of when the file closes
        data = read_json(path)
        change(data)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, **dump), encoding="utf-8")
        tmp.replace(path)
