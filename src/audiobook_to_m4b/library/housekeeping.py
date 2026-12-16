"""Leftovers in a library: empty folders, download junk, partial builds."""

import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
lazy import difflib
lazy import time

from ..archive import library_archive, move_into, prepare_archive, remove_empty_dirs
from ..constants import IMAGE_EXTS, MP4_EXTS
from ..discovery import is_audio, skip_dir
from ..probe import audit_probe
from ..util import fmt_time, norm, pmap

if TYPE_CHECKING:
    from ..library.audit import LibBook


# ---- leftovers and housekeeping -------------------------------------------------


def check_leftovers(books: list[LibBook]) -> None:
    """For an .m4b next to separate files: are those its sources? Yes when
    the .m4b opens and is as long as they are together (within 0.5%)."""
    need = [f for b in books for f in b.files if f not in b.info]
    probed = dict(zip(need, pmap(audit_probe, need)))
    for b in books:
        info = {**b.info, **{f: probed[f] for f in b.files if f in probed}}
        b.info = info
        mp4 = [
            f for f in b.files if f.suffix.lower() in MP4_EXTS and not info.get(f, {}).get("video")
        ]
        other = [f for f in b.files if f not in mp4 and not info.get(f, {}).get("video")]
        if len(mp4) != 1 or not other:
            continue
        whole = info.get(mp4[0], {})
        parts = sum(info.get(f, {}).get("duration", 0) for f in other)
        length = whole.get("duration", 0)
        same = whole.get("ok") and parts > 0 and abs(length - parts) <= max(5.0, 0.005 * parts)
        if same:
            verdict = (
                f"the .m4b is as long as they are ({fmt_time(length)}), so they look "
                "like its sources; --clean archives them"
            )
        elif parts < length:
            verdict = (
                f"they are {fmt_time(length - parts)} shorter than the .m4b "
                f"({fmt_time(parts)} against {fmt_time(length)}): a file missing? "
                "left alone"
            )
        else:
            verdict = (
                f"the .m4b is {fmt_time(parts - length)} shorter than they are "
                f"({fmt_time(length)} against {fmt_time(parts)}): incomplete? left alone"
            )
        b.problems = [(c, f"{m}; {verdict}" if c == "mixed" else m) for c, m in b.problems]
        if same:
            b.leftovers = other


# Download and file-system leftovers: --clean moves them to _replaced/_clean/.
JUNK_RE = re.compile(
    r"(?i)^(?:\.smbdelete.*|thumbs\.db|desktop\.ini|\.ds_store"
    r"|torrent[ _]downloaded[ _]from.*\.txt|uploaded[ _]by.*\.txt"
    r"|.*\.(?:torrent|nfo|sfv|url|par2|md5|wax))$"
)
PROGRAM_EXTS = frozenset({".exe", ".swf", ".bat", ".com", ".msi", ".lnk", ".scr"})
# What a folder without audio may hold and still be leftovers to move away.
# Plain .txt is not here: a reading order or placeholder note is the user's.
LEFTOVER_EXTS = frozenset(
    {
        ".nfo",
        ".sfv",
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".bmp",
        ".opf",
        ".cue",
        ".m3u",
        ".log",
        ".url",
        ".torrent",
        ".db",
        ".ini",
        ".md5",
        ".par2",
        ".wax",
        ".nzb",
    }
)
PARTIAL_RE = re.compile(r"^\..+\.partial\.(?:m4b|m4a|mp4)$")
AUDIBLE_EXTS = frozenset({".aa", ".aax"})
# Files Audiobookshelf takes as an ebook: one of these makes its folder a book.
ABS_EBOOK_EXTS = frozenset({".epub", ".pdf", ".mobi", ".azw3", ".cbr", ".cbz"})
CLEAN_DIR = "_clean"  # inside the library's _replaced/


@dataclass
class Housekeeping:
    junk: list[Path] = field(default_factory=list)
    programs: list[Path] = field(default_factory=list)
    partials: list[Path] = field(default_factory=list)  # from builds killed hard
    empty: list[Path] = field(default_factory=list)  # no audio, only leftovers
    kept: list[tuple[Path, str]] = field(default_factory=list)  # no audio, other files
    audible: list[Path] = field(default_factory=list)
    # an ebook loose in a folder whose subfolders hold books: Audiobookshelf
    # makes the folder one ebook item and the books below it disappear.
    # (folder, its ebooks, the subfolder each ebook most likely belongs in)
    hiding: list[tuple[Path, list[tuple[str, Path | None]]]] = field(default_factory=list)


def ebook_home(ebook: str, folders: list[Path]) -> Path | None:
    """The book folder an ebook's name matches best, if any matches well."""
    want = norm(Path(ebook).stem.replace("_", " "))
    best, score = None, 0.0
    for d in folders:
        have = norm(d.name)
        if not have or not want:
            continue
        if have in want or want in have:
            r = 0.9 + 0.1 * min(len(have), len(want)) / max(len(have), len(want))
        else:
            r = difflib.SequenceMatcher(None, want, have).ratio()
        if r > score:
            best, score = d, r
    return best if score >= 0.6 else None


def housekeeping(root: Path, only: str | None = None) -> Housekeeping:
    hk = Housekeeping()
    files: dict[Path, list[str]] = {}
    kids: dict[Path, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        # Top-level folders starting with "_" are the user's own (or _replaced).
        dirnames[:] = [
            x
            for x in dirnames
            if not skip_dir(here, x) and not (here == root and x.startswith("_"))
        ]
        files[here] = filenames
        kids[here] = [here / x for x in dirnames]
    audio_below: dict[Path, bool] = {}
    for d in sorted(files, key=lambda p: len(p.parts), reverse=True):
        audio_below[d] = any(is_audio(d / f) for f in files[d]) or any(
            audio_below[k] for k in kids[d]
        )

    def wanted(p: Path) -> bool:
        return not only or only.casefold() in p.relative_to(root).as_posix().casefold()

    now = time.time()
    for d, names in files.items():
        if not wanted(d):
            continue
        if d != root and not audio_below[d] and (d.parent == root or audio_below[d.parent]):
            inside = [x for x in d.rglob("*") if x.is_file() and "@eaDir" not in x.parts]
            other = sorted(
                {
                    x.suffix.lower() or x.name
                    for x in inside
                    if x.suffix.lower() not in LEFTOVER_EXTS and not JUNK_RE.match(x.name)
                }
            )
            pictures = any(x.suffix.lower() in IMAGE_EXTS | {".gif", ".bmp"} for x in inside)
            if pictures and not other and len(d.relative_to(root).parts) > 2:
                pass  # maps or artwork that go with the book around them
            elif other:
                hk.kept.append((d, ", ".join(other[:4]) + (" ..." if len(other) > 4 else "")))
            else:
                hk.empty.append(d)
        if not audio_below[d]:
            continue  # moved as a whole (or kept) above
        ebooks = sorted(
            f for f in names if Path(f).suffix.lower() in ABS_EBOOK_EXTS and not f.startswith(".")
        )
        homes = [k for k in kids[d] if audio_below[k]]
        if d != root and ebooks and homes and not any(is_audio(d / f) for f in names):
            hk.hiding.append((d, [(e, ebook_home(e, homes)) for e in ebooks]))
        for f in names:
            p = d / f
            if JUNK_RE.match(f):
                hk.junk.append(p)
            elif p.suffix.lower() in PROGRAM_EXTS:
                hk.programs.append(p)
            elif PARTIAL_RE.match(f):
                try:
                    if now - p.stat().st_mtime > 3600:  # not a build in progress
                        hk.partials.append(p)
                except OSError:
                    pass
            elif p.suffix.lower() in AUDIBLE_EXTS:
                hk.audible.append(p)
    # .aa/.aax alone in a folder make it "without audio" above; list them anyway.
    for d in hk.kept:
        hk.audible += [x for x in d[0].rglob("*") if x.suffix.lower() in AUDIBLE_EXTS]
    return hk


def print_housekeeping(hk: Housekeeping, root: Path) -> None:
    def rel(p: Path) -> str:
        return p.relative_to(root).as_posix()

    hiding = []
    for d, ebooks in hk.hiding:
        for e, home in ebooks:
            to = f"move it into {home.name}/" if home else "no book folder matches its name"
            hiding.append(f"{rel(d)}/{e}  [{to}]")
    sections = [
        (
            "Ebooks beside book folders: Audiobookshelf makes the folder one ebook and "
            "doesn't show the books inside it",
            hiding,
        ),
        (
            "Folders without audio, holding only leftovers (--clean moves them)",
            [rel(d) for d in hk.empty],
        ),
        (
            "Folders without audio that hold other files (left alone; move them yourself)",
            [f"{rel(d)}  [{what}]" for d, what in hk.kept],
        ),
        ("Download and file-system leftovers (--clean moves them)", [rel(p) for p in hk.junk]),
        (
            "Unfinished builds left by an interrupted run (--clean moves them)",
            [rel(p) for p in hk.partials],
        ),
        ("Programs (left alone)", [rel(p) for p in hk.programs]),
        (
            "Audible files this script can't read yet (Audiobookshelf doesn't see them)",
            [rel(p) for p in hk.audible],
        ),
    ]
    if not any(items for _, items in sections):
        return
    print("\nHousekeeping:")
    for heading, items in sections:
        if not items:
            continue
        print(f"\n{heading}: {len(items)}")
        for x in items[:25]:
            print(f"  {x}")
        if len(items) > 25:
            print(f"  ... and {len(items) - 25} more")


def clean_library(hk: Housekeeping, books: list[LibBook], root: Path, args) -> list[Path]:
    """Move leftovers out of the library (to _replaced/, never deleted).
    Returns the book folders whose files changed (for Audiobookshelf)."""
    archive = library_archive(root)
    bin_ = archive / CLEAN_DIR
    sources = [b for b in books if b.leftovers]
    total = len(hk.empty) + len(hk.junk) + len(hk.partials) + sum(len(b.leftovers) for b in sources)
    print(
        f"\nClean: {len(hk.empty)} folder(s) without audio, {len(hk.junk)} leftover "
        f"file(s), {len(hk.partials)} unfinished build(s), and the old sources of "
        f"{len(sources)} book(s) to {archive}/",
        file=sys.stderr,
    )
    if args.dry_run or not total:
        for b in sources:
            print(
                f"  would archive {len(b.leftovers)} file(s) from {b.folder.relative_to(root)}",
                file=sys.stderr,
            )
        return []
    problems: list[str] = []
    for d in hk.empty:
        target = bin_ / d.relative_to(root)
        n = 1
        while target.exists():
            target = target.with_name(f"{d.name} ({n})")
            n += 1
        prepare_archive(target.parent)
        try:
            shutil.move(str(d), str(target))
        except OSError as e:
            problems.append(f"{d.relative_to(root)}: {e}")
    for p in [*hk.junk, *hk.partials]:
        try:
            move_into([p], bin_, root)
        except OSError as e:  # e.g. a .smbdelete file the share still holds open
            problems.append(f"{p.relative_to(root)}: {e}")
    changed = []
    for b in sources:
        move_into(b.leftovers, archive / b.folder.relative_to(root), b.folder)
        remove_empty_dirs(b.folder)
        changed.append(b.folder)
        print(
            f"  archived {len(b.leftovers)} source file(s) from {b.folder.relative_to(root)}",
            file=sys.stderr,
        )
    print(
        f"  moved {total - len(problems)} item(s)"
        + (f"; {len(problems)} couldn't be moved:" if problems else ""),
        file=sys.stderr,
    )
    for msg in problems[:20]:
        print(f"    {msg}", file=sys.stderr)
    return changed
