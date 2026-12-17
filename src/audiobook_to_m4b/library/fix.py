"""Converting books that won't play on Apple devices (--fix)."""

import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..archive import library_archive
from ..build import build_book
from ..constants import MP4_EXTS
from ..plan import plan_book, print_plan
from ..util import die, is_collection

if TYPE_CHECKING:
    from ..library.audit import LibBook
    from ..options import Options


# ---- fix ----------------------------------------------------------------------

# "3 - The Hero of Ages (GraphicAudio)", "2.5. Edgedancer": a book's folder
# inside its series' folder, as Audiobookshelf reads them.
SERIES_BOOK_RE = re.compile(
    r"^(?P<n>\d{1,3}(?:\.\d+)?)\s*[-.]\s+(?P<title>.+?)"
    r"(?:\s*\((?P<ed>[^()]*(?:audio|unabridged|abridged|cast|"
    r"dramati[sz]ed|bbc|radio|edition)[^()]*)\))?$",
    re.IGNORECASE,
)


def layout_metadata(folder: Path, root: Path, a: Options) -> Options:
    """Title, series and number from an Author/Series/N - Title folder, where
    the options don't name them: the layout is a choice made on purpose,
    unlike tags (an album tag of 'BRANDON SANDERSON MISTBORN GRAPHIC AUDIO')."""
    rel = folder.relative_to(root).parts
    if len(rel) != 3 or not (m := SERIES_BOOK_RE.match(rel[2])):
        return a
    return replace(
        a,
        title=a.title or m["title"].strip(),
        series=a.series or rel[1],
        series_part=a.series_part or m["n"],
    )


def fix_book(b: LibBook, root: Path, args: Options) -> Path:
    """Convert a library book to one .m4b where it is, archiving the old files."""
    mp4 = [f for f in b.files if f.suffix.lower() in MP4_EXTS]
    # A library's top folders are authors; use that if the tags name nobody.
    # A collection folder ("Star Wars") names nobody: ask Audible instead.
    top = b.folder.relative_to(root).parts[0] if b.depth >= 1 else None
    a = replace(
        args,
        output_dir=None,
        force=True,
        output=str(mp4[0]) if len(mp4) == 1 and len(b.files) == 1 else None,
        author_fallback=None if is_collection(top) else top,
        lookup=args.lookup or is_collection(top),
        # Joining "Title, Part 1.m4b", "Part 2.m4b": their album may say "Part 1".
        strip_part=b.has("parts"),
        clean_title=True,  # "(Unabridged)", "(62kbps)" don't belong in a library's titles
    )
    a = layout_metadata(b.folder, root, a)
    plan = plan_book(b.folder, a)
    if plan.output in b.files and len(b.files) > 1:
        die(
            f"the joined book would be named {plan.output.name}, like one of its parts; "
            "rename that part first"
        )
    plan.archive_dir = library_archive(root) / b.folder.relative_to(root)
    a = replace(a, archive_sources=str(plan.archive_dir))
    print_plan(plan)
    return build_book(plan, a)
