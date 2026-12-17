"""--fix tags: notes taken out of title tags in place, without a rebuild.

A title tagged "Atomic Habits (Unabridged)" or "Excession (128kbps)" plays
fine, so --fix never rebuilds it, and the note stays in every list that shows
the title. This rewrites only the title, album and their sort atoms of each
MP4 file with mutagen (shorter titles fit in the space the old ones took, so
the audio isn't moved), and the title Audiobookshelf stored for the book.
"(Abridged)" stays: it says what the recording is.

The old values are kept in STATE_DIR/retitled.json, by file, so a change can
be undone by hand.
"""

import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mutagen.mp4 import MP4

from ..constants import MP4_EXTS, STATE_DIR
from ..metadata import clean_title
from ..output import say, warn
from ..probe import audit_probe
from ..state import update_json
from ..util import json_obj

if TYPE_CHECKING:
    from ..audiobookshelf import AbsServer
    from ..library.audit import LibBook

# Title, album, and their sort keys: the atoms a title note can sit in.
ATOMS = ("\xa9nam", "\xa9alb", "sonm", "soal")
NAMES = {"\xa9nam": "title", "\xa9alb": "album", "sonm": "sort title", "soal": "sort album"}


def clean(title: str) -> str:
    return clean_title(title, abridged=False)


def title_notes(b: LibBook) -> str | None:
    """What a book's title tags hold that they shouldn't, as the audit says
    it; None if nothing, or if it isn't all MP4 files (only those are
    retagged)."""
    if not b.files or any(f.suffix.lower() not in MP4_EXTS for f in b.files):
        return None
    found = sorted(
        {
            (v, clean(v))
            for f in b.files
            for key in ("album", "title")
            if (v := b.info.get(f, {}).get(key)) and clean(v) != v
        }
    )
    if not found:
        return None
    old, new = found[0]
    return f"tag {old!r}, clean {new!r}" + (f" (+{len(found) - 1} more)" if len(found) > 1 else "")


@dataclass
class Retitle:
    path: Path
    old: dict[str, str]  # atom -> value
    new: dict[str, str]


def plan_retitle(b: LibBook) -> list[Retitle]:
    """The tag changes for each of a book's files that has any."""
    out: list[Retitle] = []
    for f in b.files:
        tags = cast("dict[str, list[Any]] | None", MP4(str(f)).tags)
        if tags is None:
            continue
        old: dict[str, str] = {}
        new: dict[str, str] = {}
        for atom in ATOMS:
            values = tags.get(atom) or []
            if values and isinstance(values[0], str) and clean(values[0]) != values[0]:
                old[atom], new[atom] = values[0], clean(values[0])
        if new:
            out.append(Retitle(f, old, new))
    return out


def retitled_file() -> Path:
    return STATE_DIR.expanduser() / "retitled.json"


def apply_retitle(r: Retitle) -> None:
    """Write the new values, keeping the old ones in retitled.json first (the
    first old ones, if a file is retitled twice). Raises OSError if the file
    can't be written or its length changed."""
    before = audit_probe(r.path).get("duration")
    if not before:
        raise OSError(f"{r.path.name}: ffprobe can't read its length; left as it is")
    when = time.strftime("%Y-%m-%d %H:%M:%S")

    def keep(data: dict[str, Any]) -> None:
        data.setdefault(str(r.path), {"when": when, "tags": r.old})

    update_json(retitled_file(), keep, indent=1, ensure_ascii=False)
    mp4 = MP4(str(r.path))
    tags = mp4.tags
    assert tags is not None
    for atom, value in r.new.items():
        tags[atom] = [value]
    mp4.save()  # pyright: ignore[reportUnknownMemberType]  # mutagen: untyped
    after = audit_probe(r.path).get("duration")
    if after != before:
        raise OSError(f"{r.path.name}: length {before} before, {after} after retagging")


def describe(r: Retitle) -> list[str]:
    return [f"  {NAMES[a]}: {r.old[a]!r} -> {r.new[a]!r}" for a in ATOMS if a in r.new]


def retitle_abs(srv: AbsServer, folders: list[Path]) -> None:
    """Take the same notes out of the title Audiobookshelf stored for each
    book (its own title, which may have been edited or matched there: only
    the notes go)."""

    def key(s: str) -> str:
        return unicodedata.normalize("NFC", s).casefold()

    want = {key(f.resolve().as_posix()): f for f in folders}
    for it in srv.items(max_age=0):
        rel = key((it.get("relPath") or "").strip("/"))
        if not rel or it.get("isFile"):
            continue
        if not any(k == rel or k.endswith("/" + rel) for k in want):
            continue
        item = srv.get(f"/api/items/{it['id']}")  # a listing may leave out the metadata
        meta = json_obj(json_obj(item, "media"), "metadata")
        title = str(meta.get("title") or "")
        if title and (new := clean(title)) != title:
            srv.request("PATCH", f"/api/items/{it['id']}/media", {"metadata": {"title": new}})
            say(f"Audiobookshelf: {title!r} -> {new!r}")


def run_retitle(books: list[LibBook], root: Path, dry_run: bool) -> tuple[list[Path], list[str]]:
    """Retag the books with title notes: (folders changed, failures)."""
    changed: list[Path] = []
    failed: list[str] = []
    todo = [b for b in books if b.fixable("tags")]
    say(f"\nTitles: {len(todo)} book(s) to clean")
    for b in todo:
        where = b.folder.relative_to(root).as_posix()
        try:
            plans = plan_retitle(b)
        except Exception as e:  # mutagen raises its own errors for a damaged file
            failed.append(f"{where}: {e}")
            continue
        if not plans:
            continue
        say(f"\n=== {where}")
        for r in plans:
            for line in describe(r) if len(plans) == 1 else [f"  {r.path.name}", *describe(r)]:
                say(line)
            if dry_run:
                continue
            try:
                apply_retitle(r)
            except Exception as e:  # mutagen's errors, or the length check
                failed.append(f"{where}: {e}")
                warn(f"{r.path.name}: not retagged: {e}")
                break
        else:
            if not dry_run:
                changed.append(b.folder)
    return changed, failed
