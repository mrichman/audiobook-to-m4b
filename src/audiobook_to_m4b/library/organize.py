"""Moving loose books into folders of their own (--organize)."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time

from ..archive import remove_empty_dirs
from ..audiobookshelf import abs_item_for, abs_progress, carried_details
from ..discovery import is_audio
from ..library.splits import holds_audio
from ..metadata import clean_title
from ..output import say, warn
from ..util import fmt_time, norm, safe_name

if TYPE_CHECKING:
    from ..audiobookshelf import AbsServer
    from ..library.audit import Group, LibBook


# ---- organize ---------------------------------------------------------------


@dataclass
class Move:
    title: str
    files: list[Path]  # current paths
    dest: Path  # new folder
    base: Path  # folder the files are moved out of
    sidecars: list[Path] = field(default_factory=list)
    mixed: bool = False  # its Audiobookshelf entry held other books too:
    # its progress isn't this book's, so not carried over
    old_item: dict[str, Any] | None = None
    progress: dict[str, Any] | None = None
    bookmarks: list[dict[str, Any]] = field(default_factory=list)


# Folder names for a second edition kept inside the first one's folder.
EDITION_DIR_RE = re.compile(
    r"(?i)^(?:new(?: version)?|unabridged|abridged|remaster(?:ed)?|"
    r"original|full cast|dramati[sz]ed)$"
)


def sidecars_of(files: list[Path], title: str, siblings: list[Path]) -> list[Path]:
    """The non-audio files beside a book's audio that belong to it: named
    like one of its files, or with its title in their name."""
    stems = {f.stem.lower() for f in files}
    want = norm(clean_title(title))
    return [
        x
        for x in siblings
        if any(x.name.lower().startswith(st) for st in stems) or (want and want in norm(x.stem))
    ]


def nested_title(b: LibBook, g: Group) -> str:
    """A name for a folder's own book: its album tag, unless that only
    repeats the folder's name; else a lone file's name without clutter
    ("1993 - Asimov; The Last Questions (Sandvold) 64k 00.18.24 {8.81mb}")."""
    album = b.info.get(g.files[0], {}).get("album")
    if album and norm(album) != norm(b.folder.name):
        return clean_title(album)
    if len(g.files) == 1:
        stem = re.sub(
            r"\{[^}]*\}|\b\d{2,3}k(?:bps)?\b|\b\d{1,2}\.\d{2}\.\d{2}\b",
            "",
            g.files[0].stem,
            flags=re.IGNORECASE,
        )
        stem = re.sub(r"^\d{1,3}\s*[-.]?\s+(?=\D)", "", stem).strip(" -_.")
        if stem:
            return stem
    return clean_title(b.folder.name)


def plan_nested(b: LibBook, root: Path, siblings: list[Path]) -> tuple[list[Move], list[str]]:
    """Move a folder's own audio into a folder of its own, below it, so that
    Audiobookshelf stops reading it and the books below as one book."""
    moves: list[Move] = []
    skipped: list[str] = []
    where = b.folder.relative_to(root).as_posix()
    inner = [d.name for d in b.folder.iterdir() if d.is_dir() and holds_audio(d, True)]
    second = any(EDITION_DIR_RE.match(n) for n in inner)
    for g in b.groups:
        title = nested_title(b, g)
        name = safe_name(title) + (" (original)" if second else "")
        dest = b.folder / name
        if dest.exists() and holds_audio(dest, True):
            skipped.append(f"{where}: {dest.relative_to(root)} already holds audio")
            continue
        moves.append(
            Move(title, g.files, dest, b.folder, sidecars_of(g.files, title, siblings), mixed=True)
        )
    return moves, skipped


def plan_moves(books: list[LibBook], root: Path) -> tuple[list[Move], list[str]]:
    moves: list[Move] = []
    skipped: list[str] = []
    for b in books:
        if not b.needs_organizing:
            continue
        where = b.folder.relative_to(root).as_posix() or "."
        siblings = [
            f
            for f in b.folder.iterdir()
            if not f.name.startswith(".") and f.is_file() and not is_audio(f)
        ]
        if b.has("nested") and not b.has("loose", "root"):
            m, sk = plan_nested(b, root, siblings)
            moves += m
            skipped += sk
            continue
        for g in b.groups:
            if not g.title:
                skipped.append(
                    f"{where}: {len(g.files)} file(s) without an album tag; "
                    "can't tell which book they belong to"
                )
                continue
            if not g.author:
                skipped.append(f"{where}: {g.title!r} has no author tag")
                continue
            dest = root / safe_name(g.author) / safe_name(clean_title(g.title))
            if dest == b.folder:
                continue
            if dest.exists() and any(is_audio(x) for x in dest.rglob("*")):
                skipped.append(f"{where}: {dest.relative_to(root)} already holds audio")
                continue
            moves.append(
                Move(g.title, g.files, dest, b.folder, sidecars_of(g.files, g.title, siblings))
            )
    return moves, skipped


def do_moves(moves: list[Move]) -> None:
    for mv in moves:
        mv.dest.mkdir(parents=True, exist_ok=True)
        for f in [*mv.files, *mv.sidecars]:
            target = mv.dest / f.relative_to(mv.base)
            target.parent.mkdir(parents=True, exist_ok=True)
            f.rename(target)
        remove_empty_dirs(mv.base)
        mv.files = [mv.dest / f.relative_to(mv.base) for f in mv.files]
        say(f"  moved {mv.title!r} to {mv.dest}")


def abs_capture(srv: AbsServer, moves: list[Move]) -> None:
    """Note each book's item, progress and bookmarks before its files move."""
    bookmarks = srv.get("/api/me").get("bookmarks", [])
    for mv in moves:
        mv.old_item = abs_item_for(srv, mv.files[0], mv.title)
        if mv.old_item and not mv.mixed:
            mv.progress = abs_progress(srv, mv.old_item["id"])
            mv.bookmarks = [x for x in bookmarks if x.get("libraryItemId") == mv.old_item["id"]]


def abs_carry_over(srv: AbsServer, moves: list[Move], timeout: float = 300) -> None:
    """Give each moved book's new item the old one's progress and bookmarks."""
    pending = [mv for mv in moves if mv.old_item]
    for mv in moves:
        if not mv.old_item:
            warn(
                f"{mv.title!r} wasn't found in Audiobookshelf before the move; nothing to "
                "carry over"
            )
    deadline = time.monotonic() + timeout
    while pending:
        for mv in list(pending):
            new = abs_item_for(srv, mv.files[0], mv.title)
            if not new or new.get("stale"):
                continue
            pending.remove(mv)
            assert mv.old_item is not None  # pending holds only these
            old_id = mv.old_item["id"]
            if new["id"] == old_id:
                say(f"Audiobookshelf: {mv.title!r} kept its entry (progress unchanged)")
                continue
            p = mv.progress or {}
            if p.get("currentTime") or p.get("isFinished"):
                srv.request(
                    "PATCH",
                    f"/api/me/progress/{new['id']}",
                    {
                        k: p[k]
                        for k in (
                            "currentTime",
                            "progress",
                            "isFinished",
                            "duration",
                            "hideFromContinueListening",
                            "finishedAt",
                            "startedAt",
                        )
                        if k in p
                    },
                )
            for bm in mv.bookmarks:
                srv.post(
                    f"/api/me/item/{new['id']}/bookmark",
                    {"time": bm["time"], "title": bm.get("title") or ""},
                )
            edits = (
                {} if mv.mixed else carried_details(mv.old_item.get("media") or {}, new["media"])
            )
            if edits:
                srv.request("PATCH", f"/api/items/{new['id']}/media", edits)
            old = srv.get(f"/api/items/{old_id}")
            removed = False
            if old.get("isMissing"):
                srv.request("DELETE", f"/api/items/{old_id}")  # the record only, not files
                removed = True
            what = (
                "is a book of its own now (the old entry held other books too, so "
                "its progress wasn't copied)"
                if mv.mixed
                else f"carried over progress ({fmt_time(p.get('currentTime') or 0)}), "
                f"{len(mv.bookmarks)} bookmark(s)"
                + (
                    f" and the details edited there ({', '.join(edits.get('metadata', {}))}"
                    + (", tags" if "tags" in edits else "")
                    + ")"
                    if edits
                    else ""
                )
            )
            say(
                f"Audiobookshelf: {mv.title!r} {what}"
                + (
                    "; removed the old entry"
                    if removed
                    else "; the old entry is still there, check it"
                )
            )
        if pending and time.monotonic() > deadline:
            warn(
                "Audiobookshelf hasn't picked up "
                + ", ".join(m.title for m in pending)
                + " yet; progress not carried over"
            )
            return
        if pending:
            time.sleep(5)
