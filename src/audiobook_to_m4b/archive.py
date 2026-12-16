"""Moving replaced and source files out of the way."""

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import DISC_RE, LIBRARY_ARCHIVE

if TYPE_CHECKING:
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
        shutil.move(str(f), str(target))


def remove_empty_dirs(d: Path) -> None:
    for x in d.iterdir():
        if x.is_dir() and DISC_RE.match(x.name):
            try:
                x.rmdir()
            except OSError:
                pass


def archive_sources(plan: BookPlan, args) -> Path:
    dest = plan.archive_dir or Path(args.archive_sources).expanduser() / plan.directory.name
    move_into([t.path for t in plan.tracks], dest, plan.source_base or plan.directory)
    remove_empty_dirs(plan.directory)
    return dest
