"""Duplicate copies of a book, and keeping the best of them (--dedupe)."""

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import difflib
lazy import itertools
lazy import time
lazy import unicodedata
lazy import urllib.error

from ..archive import archive_move, library_archive, move_into, prepare_archive
from ..audiobookshelf import abs_item_for, abs_progress
from ..constants import APPLE_DECODES, LIBRARY_ARCHIVE, MP4_EXTS, PART_RE
from ..discovery import is_audio
from ..library.organize import sidecars_of
from ..metadata import clean_title, split_series_title
from ..output import result, say, warn
from ..probe import audit_probe
from ..util import file_size, fmt_time, norm, pmap

if TYPE_CHECKING:
    from ..audiobookshelf import AbsServer
    from ..library.audit import LibBook
    from ..options import Options


# ---- duplicates --------------------------------------------------------------


@dataclass
class Copy:
    """One copy of a book, for finding duplicates."""

    label: str  # its folder (and file) below the library root
    author: str  # its author folder, composed (NFC): one author in either form
    keys: set[str]  # normalized titles it goes by
    files: list[Path]
    book: LibBook
    seconds: float = 0.0
    exact: bool = False  # every file probed, so seconds is exact
    by_length: bool = False  # matched on length only (one .m4b among several)


def title_key(s: str, author: str = "") -> str:
    """A title reduced for comparing copies: 'Foundation (McKeever)',
    'F01 - Foundation', 'Book 1 - Foundation', '1951 - Isaac Asimov -
    Foundation' and 'Foundation 01 - Foundation (new version)' all give
    'foundation'."""
    s = clean_title(s)
    m = PART_RE.match(s)
    if m and m["base"].strip(" _.,-"):
        s = m["base"]
    s = re.sub(r"^\s*(?:19|20)\d\d\s*[-.]\s+", "", s)  # "1969 - "
    parts = re.split(r"\s+[-–—]\s+", s)
    while (
        len(parts) > 1
        and author
        and (
            norm(parts[0]) in (norm(author), norm(author.rsplit(maxsplit=1)[-1]))
            or norm(author) in norm(parts[0])
        )
    ):
        parts = parts[1:]  # "Frank Herbert - "
    s = " - ".join(parts)
    s = split_series_title(s, author)[0]
    # "F01 - ", "Dune2 - ", "Book 1 - ", "Book VII - ", "01. "
    s = re.sub(r"(?i)^(?:[a-z]+\s?)?(?:\d+(?:\.\d+)?|[ivxlc]+)\s*[-.:]\s+", "", s)
    k = norm(s.replace("&", " and "))
    k = re.sub(r"^(?:the|a|an) ", "", k)
    return k if len(k) >= 4 and not k.isdigit() else ""


def copies_in(b: LibBook, root: Path) -> list[Copy]:
    if b.depth < 1 or b.has("split"):
        return []
    rel = b.folder.relative_to(root).as_posix()
    author = unicodedata.normalize("NFC", b.folder.relative_to(root).parts[0])
    files = [f for f in b.files if not b.info.get(f, {}).get("video")]
    if not files:
        return []

    def copy(label: str, names: list[str | None], fs: list[Path]) -> Copy:
        keys = {k for x in names if x and (k := title_key(x, author))}
        return Copy(label, author, keys, fs, b)

    if b.has("mixed"):  # an .m4b and its sources: one copy
        mp4 = [f for f in files if f.suffix.lower() in MP4_EXTS]
        album = next((g.title for g in b.groups if mp4[0] in g.files), None)
        return [copy(rel, [album, b.folder.name], mp4[:1])]
    if b.has("several-books"):
        out: list[Copy] = []
        for g in b.groups:
            if len(g.files) > 1 and all(f.suffix.lower() in MP4_EXTS for f in g.files):
                # Whole books sharing an album tag (Dune Saga's .m4b files).
                out += [
                    copy(f"{rel}/{f.name}", [b.info.get(f, {}).get("title"), f.stem], [f])
                    for f in g.files
                ]
            else:
                out.append(copy(f"{rel} [{g.title}]", [g.title], g.files))
        return out
    album = b.groups[0].title if b.groups else None
    out = [copy(rel, [album, b.folder.name], files)]
    mp4 = [f for f in files if f.suffix.lower() in MP4_EXTS]
    if len(mp4) > 1:
        # Whole books can share an album tag ("Dune Saga"); each file is also
        # compared with other copies by length (parts of one book won't match).
        for f in mp4:
            c = copy(f"{rel}/{f.name}", [b.info.get(f, {}).get("title"), f.stem], [f])
            c.by_length = True
            out.append(c)
    return out


def find_duplicates(books: list[LibBook], root: Path) -> list[list[Copy]]:
    """Groups of copies of one book: the same title under one author, or the
    same length to two seconds and a similar title (also across authors)."""
    copies = [c for b in books for c in copies_in(b, root)]
    parent = list(range(len(copies)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    by_key: dict[tuple[str, str], int] = {}
    for i, c in enumerate(copies):
        if c.by_length:
            continue
        for k in c.keys:
            if (c.author, k) in by_key:
                union(i, by_key[(c.author, k)])
            else:
                by_key[(c.author, k)] = i
    groups: dict[int, list[int]] = {}
    for i in range(len(copies)):
        groups.setdefault(find(i), []).append(i)
    # Exact lengths: copies in a group, and every copy whose files were all
    # probed anyway (single .m4b books), for the same-length pass.
    need = [
        f
        for g in groups.values()
        if len(g) > 1
        for i in g
        for f in copies[i].files
        if f not in copies[i].book.info
    ]
    probed = dict(zip(need, pmap(audit_probe, need)))
    for c in copies:
        infos = [c.book.info.get(f) or probed.get(f) for f in c.files]
        if all(infos):
            c.seconds, c.exact = sum(i.get("duration", 0) for i in infos if i), True
        else:
            c.seconds = c.book.seconds * len(c.files) / max(1, len(c.book.files))
    # A file among several is compared only if it could be a whole book.
    exact = sorted(
        (i for i, c in enumerate(copies) if c.exact and c.seconds > (3600 if c.by_length else 600)),
        key=lambda i: copies[i].seconds,
    )
    # Neighbours by length: a run of copies within 2 s of each other.
    for n, a in enumerate(exact):
        for b in exact[n + 1 :]:
            ca, cb = copies[a], copies[b]
            if cb.seconds - ca.seconds > 2:
                break
            # Parts of one book can be equally long (a book cut in halves).
            if (
                ca.book is not cb.book
                and find(a) != find(b)
                and any(similar_titles(x, y) for x in ca.keys for y in cb.keys)
            ):
                union(a, b)
    groups = {}
    for i in range(len(copies)):
        groups.setdefault(find(i), []).append(i)
    out = [[copies[i] for i in g] for g in groups.values() if len(g) > 1]
    for g in out:
        g.sort(key=lambda c: c.label)
    # Groups with a copy of the very same recording first.
    return sorted(out, key=lambda g: (not same_recordings(g), g[0].label))


def similar_titles(a: str, b: str) -> bool:
    """Whether two title keys name one book: the words that differ must be
    alike ('chapterhouse dune' / 'chapterhouse of dune', 'sisterhood' /
    'sistehood'), not just the words they share ('how did we find out about
    dinosaurs' / '... microwaves')."""
    if a == b or f" {a} " in f" {b} " or f" {b} " in f" {a} ":
        return True
    x, y = a.split(), b.split()
    while x and y and x[0] == y[0]:
        x, y = x[1:], y[1:]
    while x and y and x[-1] == y[-1]:
        x, y = x[:-1], y[:-1]
    rest_a, rest_b = " ".join(x), " ".join(y)
    if not rest_a or not rest_b:
        return len(rest_a + rest_b) <= 3  # one has an extra "of" or "the"
    return difflib.SequenceMatcher(None, rest_a, rest_b).ratio() >= 0.8


def same_recordings(group: list[Copy]) -> list[tuple[Copy, Copy]]:
    return [
        (a, b)
        for a, b in itertools.combinations(group, 2)
        if a.exact
        and b.exact
        and abs(a.seconds - b.seconds) <= 2
        and a.seconds > 600
        and a.book is not b.book
    ]


def describe_copy(c: Copy) -> str:
    infos = [c.book.info.get(f, {}) for f in c.files]
    i0: dict[str, Any] = next((i for i in infos if i), None) or {}
    size = sum(map(file_size, c.files))
    bits = [
        ("" if c.exact else "~") + fmt_time(c.seconds),
        f"{size / 1e6:,.0f} MB",
        i0.get("codec") or "?",
        f"{len(c.files)} files" if len(c.files) > 1 else f"{i0.get('chapters', 0)} ch",
    ]
    if i0.get("narrator"):
        bits.append(f"read by {i0['narrator'][:40]}")
    return f"{c.label}  ({', '.join(bits)})"


def print_duplicates(groups: list[list[Copy]]) -> None:
    if not groups:
        return
    same = sum(1 for g in groups if same_recordings(g))
    result(
        f"\nPossible duplicates (same title, or same length and a similar title): "
        f"{len(groups)}, {same} with copies of the very same recording"
    )
    for g in groups:
        pairs = same_recordings(g)
        twins = {id(c) for p in pairs for c in p}
        result(f"  {'same recording' if pairs else 'other editions?'}:")
        for c in g:
            result(f"    {'=' if id(c) in twins else '-'} {describe_copy(c)}")


# ---- dedupe: keep the best copy of each recording ---------------------------


def copy_is_whole(c: Copy) -> bool:
    """The copy is all the audio of its folder (its Audiobookshelf entry is it alone)."""
    b = c.book
    return set(c.files) == {f for f in b.files if not b.info.get(f, {}).get("video")}


def copy_score(c: Copy) -> tuple[bool, bool, int, bool, bool, int, int, float]:
    """Higher is better: filed as a book of its own, then chapters, cover,
    one file over many, a codec Apple devices play, then bitrate."""
    b = c.book
    filed = copy_is_whole(c) and not b.has(
        "several-books", "loose", "root", "nested", "mixed", "split"
    )
    infos = [b.info.get(f, {}) for f in c.files]
    single = len(c.files) == 1 and c.files[0].suffix.lower() in MP4_EXTS
    chapters = infos[0].get("chapters", 0) if single and infos else 0
    cover = max(
        [max(i["cover"]) for i in infos if i.get("cover")]
        + ([b.cover_px] if copy_is_whole(c) else []),
        default=0,
    )
    plays = all(i.get("codec") in APPLE_DECODES for i in infos if i)
    rate = sum(map(file_size, c.files)) / max(1.0, c.seconds)
    return (filed, chapters > 1, min(cover, 600), single, plays, chapters, cover, rate)


def twin_sets(group: list[Copy]) -> list[list[Copy]]:
    """The copies of a group that are the very same recording, in sets."""
    root_of = {id(c): id(c) for c in group}

    def find(i: int) -> int:
        while root_of[i] != i:
            i = root_of[i]
        return i

    for a, b in same_recordings(group):
        root_of[find(id(a))] = find(id(b))
    sets: dict[int, list[Copy]] = {}
    for c in group:
        sets.setdefault(find(id(c)), []).append(c)
    return [v for v in sets.values() if len(v) > 1]


@dataclass
class Dedupe:
    keep: Copy
    drop: list[Copy]
    keep_item: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None  # the furthest of the dropped copies'
    bookmarks: list[dict[str, Any]] = field(default_factory=list)
    dropped_items: list[str] = field(default_factory=list)


def plan_dedupe(groups: list[list[Copy]]) -> list[Dedupe]:
    out: list[Dedupe] = []
    for g in groups:
        for twins in twin_sets(g):
            ranked = sorted(twins, key=copy_score, reverse=True)
            out.append(Dedupe(ranked[0], ranked[1:]))
    return out


def confirm_dedupe(d: Dedupe, n: int, total: int, args: Options) -> bool:
    """Show the plan for one set; ask unless --yes. A number keeps that copy."""
    copies = [d.keep, *d.drop]
    say(f"\n[{n}/{total}] the very same recording:", always=True)
    for i, c in enumerate(copies, 1):
        say(f"  {i}. {'keep  ' if c is d.keep else 'remove'} {describe_copy(c)}", always=True)
    if args.yes or args.dry_run:
        return True
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        say("  skipped: not asked (no terminal); add --yes to accept the plan", always=True)
        return False
    while True:
        try:
            ans = input(
                f"  Move the copies marked remove to {LIBRARY_ARCHIVE}/{DUPES_DIR}/? "
                f"[y]es, [N]o, or 1-{len(copies)} to keep that one instead: "
            )
        except EOFError:
            return False
        ans = ans.strip().lower()
        if ans in ("y", "yes"):
            return True
        if ans in ("", "n", "no"):
            return False
        if ans.isdigit() and 1 <= int(ans) <= len(copies):
            d.keep = copies[int(ans) - 1]
            d.drop = [c for c in copies if c is not d.keep]
            return True


DUPES_DIR = "_duplicates"  # inside the library's _replaced/


def drop_copy(c: Copy, books: list[LibBook], root: Path) -> None:
    """Move a copy to _replaced/_duplicates/, keeping its path below the library."""
    b = c.book
    rel = b.folder.relative_to(root)
    dest = library_archive(root) / DUPES_DIR / rel
    inner = any(x.folder != b.folder and b.folder in x.folder.parents for x in books)
    if copy_is_whole(c) and not inner and b.depth >= 2:
        # The whole folder, with its cover, ebook and notes.
        target = dest
        n = 1
        while target.exists():
            target = dest.with_name(f"{dest.name} ({n})")
            n += 1
        prepare_archive(target.parent)
        archive_move(b.folder, target)
    else:
        siblings = [x for x in b.folder.iterdir() if x.is_file() and not is_audio(x)]
        title = next(iter(c.keys), c.files[0].stem)
        move_into([*c.files, *sidecars_of(c.files, title, siblings)], dest, b.folder)
    say(f"  moved {c.label} to {LIBRARY_ARCHIVE}/{DUPES_DIR}/")


def abs_capture_dedupe(srv: AbsServer, d: Dedupe) -> None:
    """Before the move: the kept copy's entry, and the dropped copies' progress."""
    title = next(iter(d.keep.keys), d.keep.files[0].stem)
    if copy_is_whole(d.keep):
        d.keep_item = abs_item_for(srv, d.keep.files[0], title)
    bookmarks = srv.get("/api/me").get("bookmarks", [])
    for c in d.drop:
        item = abs_item_for(srv, c.files[0], title)
        if not item:
            continue
        if not copy_is_whole(c):
            continue  # its entry holds other books too: it stays, and its progress isn't this one's
        d.dropped_items.append(item["id"])
        p = abs_progress(srv, item["id"]) or {}
        best = d.progress or {}
        # bool(): a copy never started has no isFinished, and None > False fails.
        if (bool(p.get("isFinished")), p.get("currentTime") or 0) > (
            bool(best.get("isFinished")),
            best.get("currentTime") or 0,
        ):
            d.progress = p
        d.bookmarks += [x for x in bookmarks if x.get("libraryItemId") == item["id"]]


def abs_carry_over_dedupe(srv: AbsServer, d: Dedupe, timeout: float = 120) -> None:
    """Give the kept copy the dropped copies' progress if it has none of its
    own, and their bookmarks; then drop their entries once they're gone."""
    name = d.keep.label
    if d.keep_item:
        kid = d.keep_item["id"]
        mine = abs_progress(srv, kid) or {}
        p = d.progress or {}
        if (p.get("currentTime") or p.get("isFinished")) and not (
            mine.get("currentTime") or mine.get("isFinished")
        ):
            srv.request(
                "PATCH",
                f"/api/me/progress/{kid}",
                {
                    k: p[k]
                    for k in (
                        "currentTime",
                        "progress",
                        "isFinished",
                        "hideFromContinueListening",
                        "finishedAt",
                        "startedAt",
                    )
                    if k in p
                },
            )
            say(
                f"Audiobookshelf: {name}: took over the removed copy's progress "
                f"({fmt_time(p.get('currentTime') or 0)})"
            )
        have = {
            round(x["time"])
            for x in srv.get("/api/me").get("bookmarks", [])
            if x.get("libraryItemId") == kid
        }
        added = 0
        for bm in d.bookmarks:
            if round(bm["time"]) not in have:
                srv.post(
                    f"/api/me/item/{kid}/bookmark",
                    {"time": bm["time"], "title": bm.get("title") or ""},
                )
                added += 1
        if added:
            say(f"Audiobookshelf: {name}: added {added} bookmark(s) from the removed copy")
    elif d.progress or d.bookmarks:
        warn(
            f"{name}: the removed copy had progress or bookmarks, but the kept copy has no "
            "Audiobookshelf entry of its own; set them by hand"
        )
    deadline = time.monotonic() + timeout
    pending = list(d.dropped_items)
    while pending and time.monotonic() < deadline:
        for iid in list(pending):
            try:
                item = srv.get(f"/api/items/{iid}")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    pending.remove(iid)
                    continue
                raise
            if item.get("isMissing") or item.get("relPath", "").startswith(LIBRARY_ARCHIVE + "/"):
                srv.request("DELETE", f"/api/items/{iid}")  # the record only
                pending.remove(iid)
        if pending:
            time.sleep(5)


def run_dedupe(
    groups: list[list[Copy]],
    books: list[LibBook],
    root: Path,
    args: Options,
    srv: AbsServer | None,
) -> list[Dedupe]:
    plans = [
        d
        for d in plan_dedupe(groups)
        if all(f.exists() for c in (d.keep, *d.drop) for f in c.files)
    ]
    say(
        f"\nDedupe: {len(plans)} set(s) of copies of the very same recording; the best "
        "copy stays (a folder of its own, then chapters, cover, one file, bitrate)"
    )
    done: list[Dedupe] = []
    for n, d in enumerate(plans, 1):
        if not confirm_dedupe(d, n, len(plans), args) or args.dry_run:
            continue
        if srv:
            try:
                abs_capture_dedupe(srv, d)
            except OSError as e:
                warn(f"Audiobookshelf request failed ({e}); progress won't be carried over")
        for c in d.drop:
            drop_copy(c, books, root)
        done.append(d)
    if done:
        say(
            f"Dedupe: moved {sum(len(d.drop) for d in done)} copy(ies) to "
            f"{library_archive(root) / DUPES_DIR}/"
        )
    return done
