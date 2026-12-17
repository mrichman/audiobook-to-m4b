"""One run at a time per folder.

A run that changes files holds a lock on the folders it works in (the folder
it was given and --output-dir). Another run on the same folders, or on one
inside or above them, is turned away rather than building the same books
twice; runs on unrelated folders go ahead side by side. The hourly scheduled
--batch that finds the last one still working is the case this is for.

Each lock is a file in STATE_DIR/locks/ naming its run and folders, held with
flock(2) for as long as the run lasts. The system lets go of it when the
process ends, however it ends, so a lock left by a crash is noticed as free
and removed. Locks are per computer (or container): runs from two computers
on one network share don't see each other's.
"""

import contextlib
import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
lazy import platform
lazy import shlex
lazy import sys
lazy import time
lazy import uuid

from .constants import STATE_DIR

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from .options import Options


@dataclass(frozen=True)
class Holder:
    """The run holding a lock: who, since when, doing what, and where."""

    pid: int
    computer: str
    started: str
    command: str
    folders: list[str]


class Busy(Exception):
    """Another run holds a lock on one of the folders this run needs."""

    def __init__(self, holder: Holder, folder: Path) -> None:
        self.holder: Holder = holder
        self.folder: Path = folder
        super().__init__(
            f"another run is already working on {folder}: "
            f"pid {holder.pid} on {holder.computer}, since {holder.started}, "
            f"`{holder.command}`; try again when it's done"
        )


def locks_dir() -> Path:
    return STATE_DIR.expanduser() / "locks"


def overlaps(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _holder(path: Path) -> Holder | None:
    """Who holds this lock file, or None if nobody does (its run ended
    without removing it, so it's removed now). Called under the registry lock."""
    try:
        f = path.open("r", encoding="utf-8")
    except FileNotFoundError:
        return None
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                return Holder(**json.load(f))
            except (ValueError, TypeError) as e:  # not ours: treat it as held, say so
                return Holder(0, "?", "?", f"unreadable lock file {path} ({e})", ["/"])
        path.unlink(missing_ok=True)  # nobody holds it: left by a run that crashed
        return None


@contextlib.contextmanager
def folder_lock(folders: Iterable[Path]) -> Generator[None]:
    """Hold a lock on these folders while the block runs; raise Busy if
    another run holds one on any of them, or on a folder inside or above one.
    Locks this process already holds don't count, so taking one inside
    another is fine."""
    mine = sorted({Path(p).expanduser().resolve() for p in folders})
    d = locks_dir()
    d.mkdir(parents=True, exist_ok=True)
    own = d / f"{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    with (d / ".registry").open("a", encoding="utf-8") as registry:
        fcntl.flock(registry, fcntl.LOCK_EX)  # one run at a time checks and takes
        for path in sorted(d.glob("*.json")):
            if path.name.startswith(f"{os.getpid()}-"):
                continue
            holder = _holder(path)
            if holder is None:
                continue
            for theirs in map(Path, holder.folders):
                for folder in mine:
                    if overlaps(folder, theirs):
                        raise Busy(holder, folder)
        held = own.open("w", encoding="utf-8")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        json.dump(
            {
                "pid": os.getpid(),
                "computer": platform.node(),
                "started": time.strftime("%Y-%m-%d %H:%M"),
                "command": shlex.join(["audiobook-to-m4b", *sys.argv[1:]]),
                "folders": [str(p) for p in mine],
            },
            held,
        )
        held.flush()
    try:
        yield
    finally:
        own.unlink(missing_ok=True)
        held.close()


def run_lock(root: Path, args: Options) -> contextlib.AbstractContextManager[None]:
    """The lock a run needs: on its folder and --output-dir when it will
    change files there, none for a dry run or a report that changes nothing."""
    if args.dry_run or args.chapters_out:
        return contextlib.nullcontext()
    if args.audit and not (args.organize or args.fix or args.clean or args.dedupe or args.fill):
        return contextlib.nullcontext()
    folders = [root if root.is_dir() else root.parent]
    library_only = args.audit or args.restore or args.purge_replaced is not None
    if args.output_dir and not library_only:
        folders.append(Path(args.output_dir))
    return folder_lock(folders)
