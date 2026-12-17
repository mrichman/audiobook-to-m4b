"""Books split across folders, and merging them."""

import contextlib
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time
lazy import urllib.error

from ..archive import library_archive, move_into
from ..audiobookshelf import abs_item_for, abs_progress, file_chapters
from ..build import build_book
from ..constants import MP4_EXTS, PART_RE
from ..discovery import find_audio, is_audio
from ..library.fix import layout_metadata
from ..media import probe_file
from ..metadata import without_part
from ..output import say, warn
from ..plan import plan_book, print_plan
from ..util import fmt_time, is_collection, json_obj, norm, safe_name

# duplicates imports organize, which imports this module.
lazy from ..library.audit import Group
lazy from ..library.duplicates import similar_titles, title_key

if TYPE_CHECKING:
    from ..audiobookshelf import AbsServer
    from ..library.audit import LibBook
    from ..options import Options


# ---- split books -------------------------------------------------------------


@dataclass
class Split:
    """A book whose parts sit in sibling folders, and where it would be merged."""

    base: str  # the part folders' common name
    parent: Path  # the folder holding the parts
    dest: Path  # the folder the merged .m4b goes in
    parts: list[tuple[int, LibBook]]  # (part number, its folder), in order
    blocker: str | None = None  # why it can't be merged as it stands
    output: Path | None = None
    total: float = 0.0
    offsets: list[float] = field(default_factory=list)  # where each part starts
    old_items: list[dict[str, Any] | None] = field(default_factory=list)
    progress: list[dict[str, Any] | None] = field(default_factory=list)
    bookmarks: list[list[dict[str, Any]]] = field(default_factory=list)


def holds_audio(d: Path, recursive: bool = False) -> bool:
    if not d.is_dir():
        return False
    found = d.rglob("*") if recursive else d.iterdir()
    return any(x.is_file() and is_audio(x) and "@eaDir" not in x.parts for x in found)


def file_facts(info: dict[str, Any], album: str | None = None) -> dict[str, str | int | None]:
    """What a file's probe says about its edition."""
    return {
        "album": info.get("album") or album,
        "author": info.get("artist"),
        "narrator": info.get("narrator"),
        "publisher": info.get("publisher"),
        "sample rate": info.get("rate") or None,
        "channels": info.get("channels") or None,
    }


def part_facts(b: LibBook) -> dict[str, str | int | None]:
    """What a part's (first probed) file says about its edition."""
    info: dict[str, Any] = (
        next((b.info[f] for f in b.files if b.info.get(f, {}).get("ok")), None) or {}
    )
    return file_facts(info, b.groups[0].title if b.groups else None)


def same_fact(what: str, a: object, b: object) -> bool:
    if what == "album":  # "Long Road, Part 1" and "Long Road (2 of 3)" are one album
        ka, kb = title_key(str(a)), title_key(str(b))
        return not ka or not kb or similar_titles(ka, kb)
    if what in ("sample rate", "channels"):
        return a == b
    na, nb = norm(str(a)), norm(str(b))  # "Cy Moor" and "Cy Moor, Jo Kim" agree
    return na in nb or nb in na


def show_fact(what: str, v: object) -> str:
    return f"{v} Hz" if what == "sample rate" else str(v) if what == "channels" else repr(v)


def edition_differences(parts: list[tuple[int, LibBook]]) -> list[str]:
    """How the parts disagree about album, author, narrator, publisher or audio
    format: signs that they are pieces of different editions."""
    return fact_differences([(n, part_facts(b)) for n, b in parts])


def fact_differences(facts: list[tuple[int, dict[str, str | int | None]]]) -> list[str]:
    """How (part number, facts) disagree, as edition_differences says."""
    out: list[str] = []
    for what in facts[0][1]:
        known = [(n, f[what]) for n, f in facts if f[what]]
        odd = next(((n, v) for n, v in known[1:] if not same_fact(what, known[0][1], v)), None)
        if odd:
            first, other = show_fact(what, known[0][1]), show_fact(what, odd[1])
            out.append(f"{what} {first} in part {known[0][0]}, {other} in part {odd[0]}")
    return out


def find_splits(books: list[LibBook], root: Path, force: bool = False) -> list[Split]:
    """Books split across sibling folders; marks each part with a 'split' problem.

    Parts that seem to be of different editions aren't merged unless force."""
    by_parent: dict[tuple[Path, str], list[tuple[int, str, LibBook]]] = {}
    for b in books:
        if b.depth < 1:
            continue
        m = PART_RE.match(b.folder.name)
        if m:
            n = int(m["n1"] or m["n2"] or m["n3"])
            base = m["base"].strip(" _.,-")
            by_parent.setdefault((b.folder.parent, norm(base)), []).append((n, base, b))
    splits: list[Split] = []
    for (parent, _), members in by_parent.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda x: x[0])
        base = next((bs for _, bs, _ in members if bs), "")
        # Parts in their own folder ("Title/part 1") merge into that folder;
        # parts loose in an author folder ("Author/Title [01]") into Author/Title,
        # and so do parts beside other books in a series folder
        # ("Author/Series/Title CD1" next to "Author/Series/Other Title").
        folders = {b.folder for _, _, b in members}
        others = any(
            x.is_dir() and x not in folders and holds_audio(x, recursive=True)
            for x in parent.iterdir()
        )
        in_book = not base or (len(parent.relative_to(root).parts) >= 2 and not others)
        dest = parent if in_book else parent / safe_name(base)
        sp = Split(base or parent.name, parent, dest, [(n, b) for n, _, b in members])
        nums = [n for n, _ in sp.parts]
        differ = edition_differences(sp.parts)
        if nums != list(range(1, len(nums) + 1)):
            sp.blocker = f"parts {', '.join(map(str, nums))}: some seem to be missing"
        elif dest == root:
            sp.blocker = "no folder to put it in"
        elif holds_audio(dest, recursive=dest != parent):
            sp.blocker = f"{dest.relative_to(root)} already holds audio"
        elif outer := next((a for a in dest.parents if root in a.parents and holds_audio(a)), None):
            sp.blocker = (
                f"it sits inside {outer.relative_to(root)}, which has audio of its "
                "own, so Audiobookshelf would still show it as part of that book"
            )
        elif bad := [
            b for _, b in sp.parts if b.has("damaged", "unreadable", "several-books", "mixed")
        ]:
            sp.blocker = (
                f"{bad[0].folder.name} needs attention first ("
                + ", ".join(
                    c
                    for c, _ in bad[0].problems
                    if c in ("damaged", "unreadable", "several-books", "mixed")
                )
                + ")"
            )
        elif differ and not force:
            sp.blocker = (
                "the parts may be different editions ("
                + "; ".join(differ)
                + "); --force merges them anyway"
            )
        for n, b in sp.parts:
            b.problems.append(
                (
                    "split",
                    f"part {n} of {max(nums)}"
                    + (f" -> {dest.relative_to(root)}/" if n == 1 else "")
                    + (f"; not merged: {sp.blocker}" if sp.blocker and n == 1 else "")
                    + (
                        f"; merging despite: {'; '.join(differ)}"
                        if differ and force and not sp.blocker and n == 1
                        else ""
                    ),
                )
            )
        splits.append(sp)
    return splits


# ---- one book in several files of one folder ------------------------------------

# A Roman numeral after a word that counts parts: "Dune, Part III", "Volume II".
ROMAN_AFTER = re.compile(r"(?i)\b(part|pt\.?|volume|vol\.?|book|dis[ck]|cd)(\s*)([ivxlc]+)\b")
ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
# Parts the same size, this close in length and with the same chapters are
# copies, if they're longer than COPY_MIN (short credits often match). A
# splitter cutting at a fixed length makes parts the same length, but not
# the same size to the byte.
COPY_SECONDS = 0.05
COPY_MIN = 600.0


def roman(s: str) -> int:
    vals = [ROMAN[c] for c in s.lower()]
    return sum(-v if i + 1 < len(vals) and v < vals[i + 1] else v for i, v in enumerate(vals))


def name_tokens(stem: str) -> list[str | int]:
    """A file name as text and numbers: 'Dune, Part II' -> ['Dune, Part ', 2, '']."""
    stem = ROMAN_AFTER.sub(lambda m: f"{m[1]}{m[2]}{roman(m[3])}", stem)
    return [int(t) if i % 2 else t.casefold() for i, t in enumerate(re.split(r"(\d+)", stem))]


def numbered_parts(stems: Sequence[str]) -> list[int] | None:
    """Each name's part number, if the names are those of one book's parts:
    the same but for numbers that count 1, 2, ... N in step ('01 Stories,
    Part 1' and '02 Stories, Part 2'; 'Dune, Part I' to 'Part IV'; 'Title -
    001' to '- 026'). None for names that differ in words ('01. Paul of
    Dune' and '02. The Winds of Dune': two books of a series)."""
    if len(stems) < 2:
        return None
    toks = [name_tokens(s) for s in stems]
    if len({len(t) for t in toks}) != 1:
        return None
    counting: list[int] | None = None
    for col in zip(*toks):
        if len(set(col)) == 1:
            continue  # the same in every name: text, or a number such as a year
        if isinstance(col[0], str):
            return None  # the words differ
        nums = [int(x) for x in col]
        if counting is None:
            counting = nums
        elif nums != counting:
            return None  # two numbers that don't move together
    if counting is None or sorted(counting) != list(range(1, len(stems) + 1)):
        return None
    return counting


def chapter_files(stems: Sequence[str], album: str | None) -> list[int] | None:
    """Each name's number, if the names are those of one book's chapters:
    the book's title, then a number counting 1 to N, then each chapter's own
    name ('Sowell - Race and Culture - 01 - Preface', '- 02 - Ch. 1, A World
    View'). The title in front is what tells them from a series' books in one
    folder, which start with the number ('01. House Atreides', '02. House
    Harkonnen'), so it must name the album (before any subtitle)."""
    book = norm(re.split(r"\s*[:;]\s+", album or "")[0])
    if len(stems) < 2 or not book:
        return None
    toks = [name_tokens(s) for s in stems]
    k = next(
        (i for i in range(min(map(len, toks))) if len({t[i] for t in toks}) > 1),
        None,
    )
    if k is None or not all(isinstance(t[k], int) for t in toks):
        return None
    nums = [int(t[k]) for t in toks]
    if sorted(nums) != list(range(1, len(stems) + 1)):
        return None
    before = norm("".join(map(str, toks[0][:k])))
    return nums if f" {book} " in f" {before} " else None


def chapter_titles(f: Path) -> list[str]:
    return [
        str(json_obj(c, "tags").get("title") or "")
        for c in probe_file(f, errors_only=True).info.get("chapters", [])
    ]


def file_parts_blocker(files: list[tuple[int, Path]], b: LibBook) -> str | None:
    """Why a folder's numbered parts shouldn't be joined as they stand."""
    infos = [b.info.get(f, {}) for _, f in files]
    codecs = {str(c) for i in infos if (c := i.get("codec"))}
    if len(codecs) > 1:
        return f"the parts hold different audio ({', '.join(sorted(codecs))})"
    durs = [(float(i.get("duration") or 0), f) for i, (_, f) in zip(infos, files)]
    for k, (d1, f1) in enumerate(durs):
        for d2, f2 in durs[k + 1 :]:
            if (
                d1 > COPY_MIN
                and abs(d1 - d2) <= COPY_SECONDS
                and f1.stat().st_size == f2.stat().st_size
                and chapter_titles(f1) == chapter_titles(f2)
            ):
                return f"{f1.name} and {f2.name} are the same size, length and chapters: copies?"
    return None


def find_file_parts(books: list[LibBook], force: bool = False) -> None:
    """Books held as numbered .m4b files in one folder ('Revelation Space, Part
    1.m4b', 'Part 2.m4b'): marks each with a 'parts' problem, which --fix all
    joins into one .m4b. Parts whose tags or audio disagree, or that look like
    copies of one file, aren't joined without force (copies never)."""
    for b in books:
        mp4 = [f for f in b.files if f.suffix.lower() in MP4_EXTS and f.parent == b.folder]
        if len(mp4) < 2 or len(mp4) != len(b.files) or b.has("damaged", "unreadable", "video"):
            continue
        albums = {b.info.get(f, {}).get("album") for f in mp4}
        album = albums.pop() if len(albums) == 1 else None
        nums = numbered_parts([f.stem for f in mp4]) or chapter_files([f.stem for f in mp4], album)
        if nums is None:
            continue
        files = sorted(zip(nums, mp4))
        facts = [(n, file_facts(b.info.get(f, {}))) for n, f in files]
        for _, fact in facts:  # "Dune, Part I" and "Dune, Part II" are one album
            if album := fact["album"]:
                fact["album"] = without_part(str(album), roman=True)
        differ = fact_differences(facts)
        blocker = file_parts_blocker(files, b)
        if not blocker and differ and not force:
            blocker = (
                "the parts may be different editions ("
                + "; ".join(differ)
                + "); --force joins them anyway"
            )
        what = f"{len(files)} files, {files[0][1].name} to {files[-1][1].name}"
        if blocker:
            b.parts_blocker = blocker
            b.problems.append(("parts", f"{what}; not joined: {blocker}"))
            continue
        b.problems = [(c, m) for c, m in b.problems if c != "several-books"]  # one book after all
        first = b.info.get(files[0][1], {})
        b.groups = [Group(first.get("album"), first.get("artist"), [f for _, f in files])]
        b.problems.append(
            ("parts", what + (f"; joining despite: {'; '.join(differ)}" if differ else ""))
        )


# Documents that came with a book; kept next to the merged .m4b.
DOC_EXTS = frozenset({".epub", ".pdf", ".mobi", ".azw", ".azw3", ".docx", ".doc", ".rtf"})


def tidy_parts(sp: Split, archive: Path) -> None:
    """After a merge: move each emptied part folder's documents to the book's
    folder and everything else (images, notes) to the archive, then remove it."""
    for _, b in sp.parts:
        part = b.folder
        if not part.is_dir():
            continue
        files = sorted(x for x in part.rglob("*") if x.is_file())
        docs = [
            x
            for x in files
            if x.suffix.lower() in DOC_EXTS
            and "@eaDir" not in x.parts
            and not (sp.dest / x.name).exists()
        ]
        for x in docs:
            shutil.move(str(x), str(sp.dest / x.name))
        move_into([x for x in files if x not in docs], archive, sp.parent)
        for x in sorted(
            (y for y in part.rglob("*") if y.is_dir()), key=lambda y: len(y.parts), reverse=True
        ):
            with contextlib.suppress(OSError):
                x.rmdir()
        try:
            part.rmdir()
        except OSError:
            warn(f"{part} isn't empty after the merge; left in place")


def merge_split(sp: Split, root: Path, args: Options) -> Path | None:
    """Build one .m4b from a split book's parts, archiving the parts (with
    --dry-run, only show the plan)."""
    top = sp.parent.relative_to(root).parts[0]
    a = replace(
        args,
        output_dir=None,
        output=None,
        force=True,
        strip_part=True,
        clean_title=True,
        author_fallback=None if is_collection(top) else top,
        lookup=args.lookup or is_collection(top),
    )
    a = layout_metadata(sp.dest, root, a)
    per_part = [find_audio(b.folder, None) for _, b in sp.parts]
    files = [f for fs in per_part for f in fs]
    plan = plan_book(sp.dest, a, files=files, cover_dir=sp.parts[0][1].folder)
    plan.archive_dir = library_archive(root) / sp.parent.relative_to(root)
    plan.source_base = sp.parent
    a = replace(a, archive_sources=str(plan.archive_dir))
    starts = {t.path: fs for t, fs in zip(plan.tracks, plan.file_starts)}
    sp.offsets = [
        min((starts[f] for f in fs if f in starts), default=plan.total) for fs in per_part
    ]
    sp.total = plan.total
    print_plan(plan)
    if args.dry_run:
        return None
    out = build_book(plan, a)
    tidy_parts(sp, plan.archive_dir)
    sp.output = out
    return out


def abs_capture_split(srv: AbsServer, sp: Split) -> None:
    """Note each part's Audiobookshelf entry, progress and bookmarks."""
    bookmarks = srv.get("/api/me").get("bookmarks", [])
    for _, b in sp.parts:
        audio = [f for f in b.files if f.exists()]
        item = None
        for q in dict.fromkeys(
            x for x in (*(g.title for g in b.groups), b.folder.name, sp.base) if x
        ):
            if audio and (item := abs_item_for(srv, audio[0], q)):
                break
        sp.old_items.append(item)
        sp.progress.append(abs_progress(srv, item["id"]) if item else None)
        sp.bookmarks.append([x for x in bookmarks if item and x.get("libraryItemId") == item["id"]])


def abs_carry_over_split(srv: AbsServer, sp: Split, timeout: float = 300) -> None:
    """Give the merged book the parts' progress and bookmarks, at their place in
    the whole, and drop the parts' entries once their files are gone."""
    if not sp.output or not any(sp.old_items):
        return
    title = file_chapters(sp.output)[0]
    deadline = time.monotonic() + timeout
    new = None
    while time.monotonic() < deadline:
        new = abs_item_for(srv, sp.output, title)
        if new and not new.get("stale"):
            break
        time.sleep(5)
    else:
        warn(
            f"Audiobookshelf hasn't picked up {title!r} yet; the parts' progress wasn't "
            "carried over"
        )
        return
    ends = [*sp.offsets[1:], sp.total]
    pos, finished, marks = 0.0, True, 0
    for i, (progress, bms) in enumerate(zip(sp.progress, sp.bookmarks)):
        p = progress or {}
        if p.get("isFinished"):
            pos = max(pos, ends[i])
        elif p.get("currentTime"):
            pos = max(pos, sp.offsets[i] + float(p["currentTime"]))
            finished = False
        else:
            finished = False
        for bm in bms:
            srv.post(
                f"/api/me/item/{new['id']}/bookmark",
                {"time": sp.offsets[i] + float(bm["time"]), "title": bm.get("title") or ""},
            )
            marks += 1
    if pos:
        srv.request(
            "PATCH",
            f"/api/me/progress/{new['id']}",
            {
                "currentTime": pos,
                "duration": sp.total,
                "progress": min(1.0, pos / sp.total),
                "isFinished": finished,
            },
        )
    dropped = 0
    for item in filter(None, sp.old_items):
        try:
            old = srv.get(f"/api/items/{item['id']}")
        except urllib.error.HTTPError:
            continue
        if old.get("isMissing"):
            srv.request("DELETE", f"/api/items/{item['id']}")  # the record only
            dropped += 1
    say(
        f"Audiobookshelf: {title!r} took over the parts' progress ({fmt_time(pos)}"
        f"{', finished' if finished and pos else ''}) and {marks} bookmark(s); removed "
        f"{dropped} of {sum(1 for x in sp.old_items if x)} part entries"
    )
