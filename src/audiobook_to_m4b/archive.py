"""Moving replaced and source files out of the way."""

import contextlib
import json
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time

from .constants import DISC_RE, LIBRARY_ARCHIVE
from .output import warn

if TYPE_CHECKING:
    from .options import Options
    from .plan import BookPlan


def library_archive(root: Path) -> Path:
    """The library's folder for replaced files (created when first used)."""
    return root / LIBRARY_ARCHIVE


def prepare_archive(dest: Path) -> None:
    """Create dest; a library archive also gets the .ignore Audiobookshelf honors."""
    dest.mkdir(parents=True, exist_ok=True)
    for d in (dest, *dest.parents):
        if d.name == LIBRARY_ARCHIVE:
            (d / ".ignore").touch()
            break


# In the library's _replaced/: one JSON line per item moved in or restored,
# so --restore knows where each came from and --purge-replaced when it came.
MOVES_LOG = ".moves.jsonl"
_log_lock = threading.Lock()


def archive_root_of(p: Path) -> Path | None:
    """The _replaced/ folder p is in, if any."""
    return next((d for d in (p, *p.parents) if d.name == LIBRARY_ARCHIVE), None)


def log_entry(arc: Path, entry: dict[str, Any]) -> None:
    with _log_lock, (arc / MOVES_LOG).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": round(time.time()), **entry}, ensure_ascii=False) + "\n")


def archive_move(src: Path, dst: Path) -> None:
    """Move a file or folder; into a library's _replaced/, noting where it came from."""
    shutil.move(str(src), str(dst))
    arc = archive_root_of(dst)
    if arc is None:
        return
    try:
        origin = src.relative_to(arc.parent).as_posix()
    except ValueError:
        origin = str(src)
    try:
        log_entry(arc, {"from": origin, "to": dst.relative_to(arc).as_posix()})
    except OSError as e:
        warn(f"couldn't note the move in {arc / MOVES_LOG} ({e}); --restore can still find it")


def move_into(files: list[Path], dest: Path, base: Path) -> None:
    """Move files to dest, keeping their paths below base; never overwrite."""
    for f in files:
        if not f.exists():
            continue
        try:
            rel = f.relative_to(base)
        except ValueError:
            rel = Path(f.name)
        target = dest / rel
        prepare_archive(target.parent)
        n = 1
        while target.exists():
            target = target.with_name(f"{f.stem} ({n}){f.suffix}")
            n += 1
        archive_move(f, target)


def remove_empty_dirs(d: Path) -> None:
    for x in d.iterdir():
        if x.is_dir() and DISC_RE.match(x.name):
            with contextlib.suppress(OSError):
                x.rmdir()


def archive_sources(plan: BookPlan, args: Options) -> Path:
    if plan.archive_dir:
        dest = plan.archive_dir
    else:
        assert args.archive_sources  # called only with --archive-sources
        dest = Path(args.archive_sources).expanduser() / plan.directory.name
    move_into([t.path for t in plan.tracks], dest, plan.source_base or plan.directory)
    remove_empty_dirs(plan.directory)
    return dest
