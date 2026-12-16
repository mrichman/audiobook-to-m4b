"""Converting books that won't play on Apple devices (--fix)."""

import argparse
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ..archive import library_archive
from ..build import build_book
from ..constants import MP4_EXTS
from ..plan import plan_book, print_plan
from ..util import is_collection

if TYPE_CHECKING:
    from ..library.audit import LibBook


# ---- fix ----------------------------------------------------------------------

# "3 - The Hero of Ages (GraphicAudio)", "2.5. Edgedancer": a book's folder
# inside its series' folder, as Audiobookshelf reads them.
SERIES_BOOK_RE = re.compile(
    r"^(?P<n>\d{1,3}(?:\.\d+)?)\s*[-.]\s+(?P<title>.+?)"
    r"(?:\s*\((?P<ed>[^()]*(?:audio|unabridged|abridged|cast|"
    r"dramati[sz]ed|bbc|radio|edition)[^()]*)\))?$",
    re.IGNORECASE,
)


def layout_metadata(folder: Path, root: Path, a: argparse.Namespace) -> None:
    """Title, series and number from an Author/Series/N - Title folder, where
    the options don't name them: the layout is a choice made on purpose,
    unlike tags (an album tag of 'BRANDON SANDERSON MISTBORN GRAPHIC AUDIO')."""
    rel = folder.relative_to(root).parts
    if len(rel) != 3 or not (m := SERIES_BOOK_RE.match(rel[2])):
        return
    a.title = a.title or m["title"].strip()
    a.series = a.series or rel[1]
    a.series_part = a.series_part or m["n"]


def fix_book(b: LibBook, root: Path, args: argparse.Namespace) -> Path:
    """Convert a library book to one .m4b where it is, archiving the old files."""
    a = argparse.Namespace(**vars(args))
    a.output_dir = None
    a.force = True
    mp4 = [f for f in b.files if f.suffix.lower() in MP4_EXTS]
    a.output = str(mp4[0]) if len(mp4) == 1 and len(b.files) == 1 else None
    # A library's top folders are authors; use that if the tags name nobody.
    # A collection folder ("Star Wars") names nobody: ask Audible instead.
    top = b.folder.relative_to(root).parts[0] if b.depth >= 1 else None
    a.author_fallback = None if is_collection(top) else top
    if is_collection(top):
        a.lookup = True
    layout_metadata(b.folder, root, a)
    plan = plan_book(b.folder, a)
    plan.archive_dir = library_archive(root) / b.folder.relative_to(root)
    a.archive_sources = str(plan.archive_dir)
    print_plan(plan)
    return build_book(plan, a)
