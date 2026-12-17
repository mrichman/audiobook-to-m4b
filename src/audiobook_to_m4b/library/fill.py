"""Chapters and covers from Audible for books that lack them (--fill)."""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import tempfile
lazy import time
lazy from concurrent.futures import ThreadPoolExecutor

lazy from mutagen.mp4 import MP4, MP4Cover

from ..archive import library_archive, move_into
from ..audible import (
    REGION_LANGUAGE,
    audnexus_chapters,
    cached_search,
    edition_authors,
    largest_image,
    names_of,
    same_edition,
    save_lookup_cache,
)
from ..audiobookshelf import abs_item_for, abs_sync_chapters
from ..chapters import audible_chapter_starts, titles_say_nothing
from ..constants import COPY_MUXER, IMAGE_EXTS, MP4_EXTS
from ..discovery import load_track
from ..jobs import Job, newest_mtime, print_failures, run_jobs
from ..library.duplicates import similar_titles, title_key
from ..metadata import author_sort, clean_title
from ..net import http_get
from ..output import say, warn
from ..probe import audit_probe
from ..util import (
    PLACEHOLDER_RE,
    BookError,
    Traced,
    ffmeta_escape,
    file_size,
    is_collection,
    json_obj,
    norm,
    pmap,
    run,
    split_long_chapters,
    without_collection,
)

if TYPE_CHECKING:
    from ..audiobookshelf import AbsServer
    from ..library.audit import LibBook
    from ..options import Options


@dataclass
class Fill:
    book: LibBook
    file: Path | None  # the .m4b to rewrite; None: a folder of separate files
    titles: list[str]  # what it may be called, best first
    authors: list[str]  # who may have written it (folder, tags)
    seconds: float
    chapters: bool  # wants chapters
    cover: bool  # wants a better cover
    have_px: int = 0
    narrator: str | None = None
    publisher: str | None = None
    edition: dict[str, Any] | None = None
    why: str = ""
    audible: dict[str, Any] | None = None  # Audnexus chapter data
    author: bool = False  # wants its author: the tag only names its collection
    collection: str | None = None  # the collection folder it is in

    @property
    def label(self) -> str:
        rel = "/".join(self.book.folder.parts[-2:])
        return f"{rel}/{self.file.name}" if self.file and len(self.book.files) > 1 else rel


# A title key that only names a kind of book, not a book.
GENERIC_TITLE_RE = re.compile(
    r"^(?:(?:an?|the|official|movie|film|abridged|unabridged|audio|complete|full cast)\s)*"
    r"(?:novell?i[sz]ation|novel|audiobook|audio ?book|audio drama|drama|dramati[sz]ation|"
    r"adaptation|abridged|unabridged|read along|collection|box(?:ed)? set|omnibus|full cast|"
    r"radio play)$"
)


def fill_targets(books: list[LibBook], root: Path, what: str) -> list[Fill]:
    """Whole books that lack chapters or a good cover, and can be filled."""
    out: list[Fill] = []
    for b in books:
        if b.depth < 1 or b.has(
            "damaged", "unreadable", "mixed", "split", "nested", "loose", "root", "video"
        ):
            continue
        top = b.folder.relative_to(root).parts[0]
        coll = top if is_collection(top) else None
        author = "" if coll else top
        for g in b.groups:
            mp4 = len(g.files) == 1 and g.files[0].suffix.lower() in MP4_EXTS
            if not mp4 and (
                b.has("several-books") or any(f.suffix.lower() in MP4_EXTS for f in g.files)
            ):
                continue
            i = b.info.get(g.files[0], {})
            if mp4 and i.get("codec") not in ("aac", "alac"):
                continue  # MP3 in an .m4b: --fix converts it first
            own = max(i["cover"]) if mp4 and i.get("cover") else 0
            px = own if b.has("several-books") else max(own, b.cover_px)
            seconds = i.get("duration", 0) if mp4 else b.seconds
            want_ch = (
                mp4
                and what in ("chapters", "both")
                and seconds > 45 * 60
                and (
                    i.get("chapters", 0) <= 1
                    or titles_say_nothing(i.get("chapter_titles") or [], i.get("album"))
                )
            )
            want_cover = what in ("covers", "both") and px < 600
            tag_author = i.get("artist") or ""
            want_author = bool(
                coll
                and mp4
                and (
                    not tag_author or is_collection(tag_author) or PLACEHOLDER_RE.match(tag_author)
                )
            )
            if not (want_ch or want_cover or want_author):
                continue
            names = [i.get("album"), i.get("title"), g.title] if mp4 else [g.title]
            if len(b.groups) == 1:
                names.append(b.folder.name)
            titles: list[str] = []
            people = {norm(p) for p in (i.get("artist"), i.get("narrator"), g.author, author) if p}
            for n in names:
                if not n or PLACEHOLDER_RE.match(n):
                    continue
                segs = re.split(r"\s+[-–—:]\s+", clean_title(n))
                # The whole name, its last part ("Prelude to Dune - 2 - House
                # Harkonnen"), its first ("Hidden Potential - The Science of ...").
                # Not a part that only says what kind of book it is ("Star Trek
                # Into Darkness - Novelization" is not "Alien: The Official Movie
                # Novelization") or who wrote it ("Get A Life - William Shatner").
                for t in (
                    title_key(n, author),
                    title_key(segs[-1], author),
                    title_key(segs[0], author),
                ):
                    if t and t not in titles and not GENERIC_TITLE_RE.match(t) and t not in people:
                        titles.append(t)
            if not titles:
                continue
            artists = [
                a
                for a in (i.get("artist"), g.author, author)
                if a and not PLACEHOLDER_RE.match(a) and not is_collection(a)
            ]
            out.append(
                Fill(
                    b,
                    g.files[0] if mp4 else None,
                    titles,
                    list(dict.fromkeys(artists)),
                    seconds,
                    want_ch,
                    want_cover,
                    px,
                    i.get("narrator"),
                    author=want_author,
                    collection=coll,
                )
            )
    return out


def find_edition(f: Fill, region: str) -> None:
    """The Audible edition of this recording: same title and author, and a
    running time within 2% (or one the tags' narrator or publisher confirm)."""
    minutes = f.seconds / 60
    seen: dict[str, dict[str, Any]] = {}
    for title in f.titles[:4]:
        for author in [*f.authors[:2], ""]:
            for p in cached_search(region, title, author):
                seen.setdefault(p.get("asin", ""), p)
            if seen:
                break
        if f.collection:  # "Star Wars Kenobi" finds what "Kenobi" alone may bury
            for p in cached_search(region, f"{f.collection} {title}", ""):
                seen.setdefault(p.get("asin", ""), p)
        if seen:
            break
    local_words = {w for a in f.authors for w in norm(a).split() if len(w) > 2}

    def same_book(p: dict[str, Any]) -> bool:
        if (lang := p.get("language")) and lang != REGION_LANGUAGE.get(region, lang):
            return False
        title = p.get("title") or ""
        keys = {
            title_key(title),
            title_key(title.split(":")[-1]),  # "Dune: House Atreides"
            title_key(f"{title} {p.get('subtitle') or ''}"),
        }
        if f.collection:  # "Star Wars: Kenobi", "Rogue Planet: Star Wars Legends"
            keys |= {title_key(x) for x in without_collection(title)}
        keys.discard("")
        authors = set(norm(" ".join(names_of(p, "authors"))).split())
        if f.collection and not local_words:
            # A collection's book names no author of its own, so the title
            # must match exactly (not "Novelization" in "Alien: The Official
            # Movie Novelization") and the edition must have an author (not
            # a podcast episode); the running time (below) confirms the rest.
            return bool(authors) and any(t == k for t in f.titles for k in keys)
        if not any(
            t == k or t.startswith(k + " ") or similar_titles(t, k) for t in f.titles for k in keys
        ):
            return False
        return bool(local_words & authors)

    cands = [p for p in seen.values() if same_book(p)]
    if not cands:
        f.why = "not found on Audible" if not seen else "no Audible title by this author matches"
        return
    cands.sort(key=lambda p: abs((p.get("runtime_length_min") or 1e9) - minutes))
    for p in cands:
        if why := same_edition(p, f.publisher, f.narrator, minutes):
            f.edition, f.why = p, why
            return
    p = cands[0]
    rt = p.get("runtime_length_min") or 0
    if rt and abs(rt - minutes) <= max(3.0, 0.02 * rt):
        f.edition, f.why = p, f"length matches ({rt} min, yours {minutes:.0f})"
        return
    f.why = (
        "no edition this long: "
        + ", ".join(f"{c.get('runtime_length_min') or '?'} min" for c in cands[:4])
        + f" against yours {minutes:.0f}"
    )


def fill_chapters(f: Fill, region: str) -> list[tuple[float, float, str]]:
    """Audible's chapter list for the edition, placed on this file's pauses."""
    assert f.edition is not None and f.file is not None  # only an .m4b wants chapters
    data = f.audible or audnexus_chapters(f.edition["asin"], region)
    track = load_track(f.file)
    starts, titles, how = audible_chapter_starts(data, track.duration, [track], [track.duration])
    m = re.match(r"(\d+) of (\d+)", how)
    if m and int(m.group(2)) >= 3 and int(m.group(1)) < 0.6 * int(m.group(2)):
        raise LookupError(f"only {how}: probably not the same recording; left alone")
    ends = [*starts[1:], track.duration]
    say(f"  chapters: {len(starts)} from Audible {f.edition['asin']} ({how})")
    return [(s, e, t) for s, e, t in zip(starts, ends, titles)]


def rewrite_mp4(
    path: Path,
    chapters: list[tuple[float, float, str]] | None,
    cover: bytes | None,
    tags: dict[str, list[Any]] | None = None,
) -> None:
    """New chapters, cover and/or tags (MP4 atom: values) for an .m4b, without
    touching its audio: copied to a new file, checked to hold the very same
    audio, then renamed (which also tells Audiobookshelf the folder changed)."""
    probe = audit_probe(path)
    codec = probe.get("codec")
    if chapters:
        chapters = split_long_chapters(chapters, probe.get("rate") or 44100)
    partial = path.with_name(f".{path.stem}.partial{path.suffix}")
    with tempfile.TemporaryDirectory(prefix="m4b-") as tmp:
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path)]
        if chapters:
            meta = Path(tmp) / "meta.txt"
            with meta.open("w", encoding="utf-8") as fh:
                fh.write(";FFMETADATA1\n")
                for start, end, name in chapters:
                    fh.write(
                        f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(start * 1000)}\n"
                        f"END={round(end * 1000)}\ntitle={ffmeta_escape(name)}\n"
                    )
            cmd += ["-f", "ffmetadata", "-i", str(meta)]
        # Tags come from the chapter source too: "-map_metadata -1" would
        # also drop the chapter titles. The file's own tags are put back
        # with mutagen below.
        src_i = "1" if chapters else "0"
        cmd += [
            "-map",
            "0:a:0",
            "-map_metadata",
            src_i,
            "-map_chapters",
            src_i,
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "-f",
            COPY_MUXER.get(codec or "", "mp4"),
            str(partial),
        ]
        try:
            out = run(cmd)
            if out.returncode != 0:
                raise BookError(f"ffmpeg failed: {out.stderr.strip()[-300:]}")
            src, dst = MP4(path), MP4(partial)
            if dst.tags is None:
                dst.add_tags()
            assert dst.tags is not None
            dst.tags.clear()
            for k, v in (src.tags or {}).items():  # pyright: ignore[reportUnknownVariableType]  # mutagen: untyped
                if not (k == "covr" and cover):
                    dst.tags[k] = v
            if cover:
                fmt = MP4Cover.FORMAT_PNG if cover[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
                dst.tags["covr"] = [MP4Cover(cover, imageformat=fmt)]
            for k, v in (tags or {}).items():
                dst.tags[k] = v
            dst.save()  # pyright: ignore[reportUnknownMemberType]  # mutagen: untyped

            def audio_md5(p: Path) -> str:
                r = run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-i",
                        str(p),
                        "-map",
                        "0:a:0",
                        "-c",
                        "copy",
                        "-f",
                        "md5",
                        "-",
                    ]
                )
                return r.stdout.strip()

            a, b = pmap(audio_md5, [path, partial])
            if not a or a != b:
                raise BookError("the rewritten file's audio differs from the original; left alone")
            if chapters:
                info = json.loads(
                    run(
                        [
                            "ffprobe",
                            "-v",
                            "error",
                            "-print_format",
                            "json",
                            "-show_chapters",
                            str(partial),
                        ]
                    ).stdout
                    or "{}"
                )
                got = [json_obj(c, "tags").get("title", "") for c in info.get("chapters", [])]
                if got != [c[2] for c in chapters]:
                    raise BookError(
                        "the rewritten file's chapters didn't come out as planned; left alone"
                    )
            partial.replace(path)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise


def apply_fill(f: Fill, root: Path, args: Options) -> Path | None:
    """Fill one book; returns the file changed."""
    try:
        return _apply_fill(f, root, args)
    except (LookupError, OSError) as e:
        raise BookError(str(e)) from e


def image_px(data: bytes) -> int:
    """The longer side of an image, in pixels (0 if it can't be read)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "csv=p=0",
        "-i",
        "pipe:0",
    ]
    with Traced(cmd) as t:
        r = subprocess.run(t.cmd, input=data, capture_output=True, check=False)
        t.rc = r.returncode
    out = r.stdout.decode()
    return max((int(x) for x in re.findall(r"\d+", out)), default=0)


def _apply_fill(f: Fill, root: Path, args: Options) -> Path | None:
    assert f.edition is not None  # only books with an edition are filled
    chapters = None
    if f.chapters and f.audible:
        try:
            chapters = fill_chapters(f, args.region)
        except LookupError as e:
            # Audible's breaks don't fit this recording; the edition's cover
            # and authors still do (the match was title and running time).
            if not (f.cover or f.author):
                raise
            say(f"  chapters: not used ({e}); the cover and author still are")
    cover = None
    url = largest_image(f.edition) if f.cover else None
    if url:
        cover = http_get(url, timeout=60)
        # Audible's "2400" link serves what it has: 500 px for some old
        # editions. Only a cover larger than the book's own is worth taking.
        px = image_px(cover)
        if px > f.have_px:
            say(f"  cover: {px} px from Audible {f.edition['asin']} (had {f.have_px or 'none'})")
        else:
            say(f"  cover: Audible's is only {px} px (had {f.have_px}); kept")
            cover = None
            f.cover = False  # nor sent to Audiobookshelf (jobs run in threads)
    tags = None
    if f.author and f.file and (names := edition_authors(f.edition)):
        name = ", ".join(names)
        tags = {
            "\xa9ART": [name],
            "aART": [name],
            "soar": [author_sort(name)],
            "soaa": [author_sort(name)],
        }
        say(
            f"  author: {name} from Audible {f.edition['asin']} (was the folder's name, "
            f"{f.collection!r})"
        )
    if not (chapters or cover or tags):
        return None
    if f.file:
        rewrite_mp4(f.file, chapters, cover, tags)
        return f.file
    # A folder of separate files: a cover.jpg beside them, the old one archived.
    d = f.book.folder
    old = [
        x
        for x in d.iterdir()
        if x.is_file() and x.stem.lower() == "cover" and x.suffix.lower() in IMAGE_EXTS
    ]
    if old:
        move_into(old, library_archive(root) / d.relative_to(root), d)
    assert cover is not None  # a folder of separate files only ever wants a cover
    tmp = d / ".cover.partial.jpg"
    tmp.write_bytes(cover)
    tmp.replace(d / "cover.jpg")
    return d / "cover.jpg"


def abs_after_fill(srv: AbsServer, fills: list[Fill], timeout: float = 300) -> None:
    """Point Audiobookshelf at the new covers, authors and chapters (it keeps
    the ones it has)."""
    pending = [f for f in fills if f.edition and (f.cover or (f.author and f.file))]
    deadline = time.monotonic() + timeout
    while pending:
        for f in list(pending):
            audio = f.file or f.book.files[0]
            item = abs_item_for(srv, audio, f.titles[0])
            if item is None or item.get("stale"):
                continue
            pending.remove(f)
            assert f.edition is not None  # pending holds only books with one
            try:
                if f.cover:
                    srv.post(f"/api/items/{item['id']}/cover", {"url": largest_image(f.edition)})
                    say(f"Audiobookshelf: {f.label}: cover updated")
                if f.author and f.file:
                    srv.request(
                        "PATCH",
                        f"/api/items/{item['id']}/media",
                        {
                            "metadata": {
                                "authors": [{"name": a} for a in edition_authors(f.edition)]
                            }
                        },
                    )
                    say(f"Audiobookshelf: {f.label}: author updated")
            except OSError as e:
                warn(f"Audiobookshelf didn't take the cover or author for {f.label} ({e})")
        if pending and time.monotonic() > deadline:
            warn(
                "Audiobookshelf hasn't picked up "
                + ", ".join(f.label for f in pending)
                + " yet; covers not updated there"
            )
            return
        if pending:
            time.sleep(5)
    chaptered = [f.file for f in fills if f.file and f.chapters and f.audible]
    if chaptered:
        abs_sync_chapters(srv, chaptered)


ROMAN_RE = re.compile(r"^(x{0,3})(ix|iv|v?i{0,3})$")


def numerals_as_digits(key: str) -> str:
    """A title key with Roman numerals as digits, for comparing 'star trek v
    the final frontier' with 'star trek 5 the final frontier'. 'i' stays a
    word ('i q', 'i am spock')."""

    def one(w: str) -> str:
        m = ROMAN_RE.match(w)
        if w == "i" or not w or not m:
            return w
        tens, ones = m.groups()
        value = {"ix": 9, "iv": 4}.get(ones, ones.count("i") + 5 * ones.startswith("v"))
        return str(10 * len(tens) + value)

    return " ".join(one(w) for w in key.split())


def library_titles(books: list[LibBook]) -> dict[str, set[Path]]:
    """Each title key (numerals as digits) found in the library, and the
    book folders that carry it in a tag, a group or a folder name."""
    out: dict[str, set[Path]] = {}
    for b in books:
        names: list[str | None] = [b.folder.name]
        for g in b.groups:
            i = b.info.get(g.files[0], {}) if g.files else {}
            names += [g.title, i.get("album"), i.get("title")]
        for n in names:
            if n and (k := title_key(n)):
                out.setdefault(numerals_as_digits(k), set()).add(b.folder)
    return out


def edition_elsewhere(f: Fill, titles: dict[str, set[Path]]) -> Path | None:
    """Another book in the library whose own title is the edition's whole
    title when this one only shares part of it: Audible's 'Star Trek 5: the
    Final Frontier' is the folder 'Star Trek V - The Final Frontier', not
    Diane Carey's 'Final Frontier', however close their running times."""
    assert f.edition is not None
    title = f.edition.get("title") or ""
    full = {
        numerals_as_digits(k)
        for k in (title_key(title), title_key(f"{title} {f.edition.get('subtitle') or ''}"))
        if k
    }
    if full & {numerals_as_digits(t) for t in f.titles}:
        return None
    own = f.book.folder if f.book else None
    return next((p for k in sorted(full) for p in sorted(titles.get(k, ())) if p != own), None)


def run_fill(
    books: list[LibBook], root: Path, args: Options, library: list[LibBook] | None = None
) -> tuple[list[Fill], list[str]]:
    """Fill the books that want it; library is every book (not only those
    --only picked), for edition_elsewhere."""
    assert args.fill  # run only with --fill
    fills = fill_targets(books, root, args.fill)
    if args.limit:
        fills = fills[: args.limit]
    say(
        f"\nFill: looking up {len(fills)} book(s) on Audible "
        f"({sum(f.chapters for f in fills)} without chapters, "
        f"{sum(f.cover for f in fills)} without a good cover, "
        f"{sum(f.author for f in fills)} with a collection's name as author) ..."
    )

    titles = library_titles(library or books)

    def look(f: Fill) -> None:
        try:
            find_edition(f, args.region)
            if f.edition and (other := edition_elsewhere(f, titles)):
                f.why = (
                    f"Audible's {f.edition.get('title')!r} is "
                    f"{other.relative_to(root)}, not this book"
                )
                f.edition = None
            if f.edition and f.chapters:
                try:
                    f.audible = audnexus_chapters(f.edition["asin"], args.region)
                except (LookupError, OSError) as e:
                    f.why += f"; no chapter list ({e})"
                if f.audible and len(f.audible.get("chapters") or []) < 2:
                    f.audible = None  # one chapter is what the book has already
                    f.why += "; Audible lists no chapters either"
        except OSError as e:
            f.why = f"lookup failed ({e})"

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(look, fills))
    save_lookup_cache()
    found = [
        f
        for f in fills
        if f.edition
        and ((f.chapters and f.audible) or f.cover or (f.author and edition_authors(f.edition)))
    ]
    missed = [f for f in fills if f not in found]
    for f in found:
        assert f.edition is not None  # found holds only books with one
        what = [
            w
            for w, on in (
                ("chapters", f.chapters and f.audible),
                ("cover", f.cover),
                ("author", f.author),
            )
            if on
        ]
        n = len(f.audible["chapters"]) if f.audible and what[0] == "chapters" else 0
        say(
            f"  {f.book.folder.relative_to(root)}"
            + (f"/{f.file.name}" if f.file and len(f.book.files) > 1 else "")
            + f": {' and '.join(what)}"
            + (f" ({n} chapters)" if n else "")
            + f" from {f.edition['asin']} {f.edition.get('title')!r} ({f.why})"
        )
    if missed:
        say(f"  not filled: {len(missed)}")
        for f in missed if args.dry_run else missed[:10]:
            say(
                f"    {f.book.folder.relative_to(root)}"
                + (f"/{f.file.name}" if f.file and len(f.book.files) > 1 else "")
                + f": {f.why}"
            )
        if not args.dry_run and len(missed) > 10:
            say(f"    ... and {len(missed) - 10} more (-n lists them all)")
    if args.dry_run or not found:
        return [], []
    jobs = [
        Job(
            f"{f.book.folder.relative_to(root)} (fill)",
            f"fill:{f.file or f.book.folder}",
            f.seconds if f.chapters else 0,
            file_size(f.file) if f.file else 0,
            f.book.folder,
            newest_mtime([f.file] if f.file else f.book.files),
            lambda f=f: apply_fill(f, root, args),
        )
        for f in found
    ]
    written, fails = run_jobs(jobs, args, root)
    done = [f for f in found if (f.file or f.book.folder / "cover.jpg") in written]
    say(f"\nFill: {len(done)} book(s) filled, {len(fails)} failed", always=bool(done or fails))
    print_failures(fails)
    return done, [n for n, _ in fails]
