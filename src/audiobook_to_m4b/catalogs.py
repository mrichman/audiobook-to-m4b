"""Books Audible doesn't sell: LibriVox's public-domain recordings (their
readers and their sections' titles) and Open Library's catalog (author, year,
cover). --lookup turns to them when Audible has no match."""

import re
from dataclasses import dataclass, field
from typing import Any
lazy import urllib.error
lazy import urllib.parse

from .audible import html_to_text, placeholder_author
from .metadata import clean_title
from .net import http_json
from .util import fmt_time, norm

LIBRIVOX_API = "https://librivox.org/api/feed/audiobooks/"
OPEN_LIBRARY_SEARCH = "https://openlibrary.org/search.json"
OPEN_LIBRARY_COVER = "https://covers.openlibrary.org/b/id/{}-L.jpg"
# What LibriVox adds to a title to tell its recordings of a book apart.
RECORDING_NOTE_RE = re.compile(
    r"(?i)\s*\((?:version\s*\d+|dramatic reading|abridged|solo(?: version)?)\)\s*$"
)


@dataclass
class Recording:
    """A LibriVox recording of a book."""

    id: str
    title: str
    authors: list[str]
    readers: list[str]
    seconds: float
    sections: list[tuple[str, float]]  # each section's title and length
    description: str = ""
    genre: str | None = None
    gutenberg: str | None = None  # the Project Gutenberg book its text came from


@dataclass
class Work:
    """A book in Open Library."""

    key: str
    title: str
    authors: list[str]
    year: str | None = None
    cover_url: str | None = None


@dataclass
class OtherLookup:
    recording: Recording | None = None
    confirmed: bool = False  # the recording's length matches: it's these files
    work: Work | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def found(self) -> str:
        bits: list[str] = []
        if r := self.recording:
            bits.append(f"LibriVox #{r.id}" + ("" if self.confirmed else " (another recording)"))
        if self.work:
            bits.append(f"Open Library {self.work.key.rsplit('/', 1)[-1]}")
        return " and ".join(bits) or "nothing on LibriVox or Open Library"


def title_key(title: str) -> str:
    return norm(clean_title(RECORDING_NOTE_RE.sub("", title)))


def same_author(local: str, names: list[str]) -> bool:
    """Whether the local author (empty: unknown) is one of names: a surname
    is enough ("Burroughs" is Edgar Rice Burroughs)."""
    words = {w for w in norm(local).split() if len(w) > 2}
    return not words or bool(words & set(norm(" ".join(names)).split()))


def parse_recording(book: dict[str, Any]) -> Recording:
    sections: list[dict[str, Any]] = sorted(
        book.get("sections") or [], key=lambda s: int(s.get("section_number") or 0)
    )
    readers: list[str] = []
    for s in sections:
        people: list[dict[str, Any]] = s.get("readers") or []
        for r in people:
            if (name := (r.get("display_name") or "").strip()) and name not in readers:
                readers.append(name)
    source = book.get("url_text_source") or ""
    gutenberg = re.search(r"gutenberg\.org/(?:ebooks|etext)/(\d+)", source)
    genres: list[dict[str, Any]] = book.get("genres") or []
    authors: list[dict[str, Any]] = book.get("authors") or []
    return Recording(
        id=str(book.get("id") or ""),
        title=book.get("title") or "",
        authors=[
            " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x) for a in authors
        ],
        readers=readers,
        seconds=float(book.get("totaltimesecs") or 0),
        sections=[
            (str(s.get("title") or "").strip(), float(s.get("playtime") or 0)) for s in sections
        ],
        description=html_to_text(book.get("description") or ""),
        genre=genres[0].get("name") if genres else None,
        gutenberg=gutenberg[1] if gutenberg else None,
    )


def librivox_get(**params: str) -> list[Recording]:
    query = urllib.parse.urlencode({**params, "format": "json", "extended": "1"})
    try:
        data = http_json(f"{LIBRIVOX_API}?{query}", timeout=30)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # LibriVox's answer when nothing matches
            return []
        raise
    books: list[dict[str, Any]] = data.get("books") or []
    return [parse_recording(b) for b in books]


def librivox_by_id(book_id: str) -> Recording:
    found = librivox_get(id=book_id)
    if not found:
        raise LookupError(f"no LibriVox recording #{book_id}")
    return found[0]


def find_recording(title: str, author: str, seconds: float) -> tuple[Recording | None, bool]:
    """The LibriVox recording of this book closest in length, and whether
    its length matches these files' (to 3%, or 5 minutes)."""
    want = title_key(title)
    if not want:
        return None, False
    cands = [
        r
        for r in librivox_get(title=f"^{clean_title(title)}")
        if title_key(r.title) == want and same_author(author, r.authors)
    ]
    if not cands:
        return None, False
    best = min(cands, key=lambda r: abs(r.seconds - seconds))
    return best, abs(best.seconds - seconds) <= max(300.0, 0.03 * best.seconds)


def find_work(title: str, author: str) -> Work | None:
    """The Open Library work with this title (and author)."""
    want = title_key(title)
    if not want:
        return None
    params = {"title": clean_title(title), "limit": "10"}
    params["fields"] = "key,title,author_name,first_publish_year,cover_i"
    if author:
        params["author"] = author
    data = http_json(f"{OPEN_LIBRARY_SEARCH}?{urllib.parse.urlencode(params)}", timeout=30)
    docs: list[dict[str, Any]] = data.get("docs") or []
    for d in docs:
        names: list[str] = d.get("author_name") or []
        if title_key(d.get("title") or "") == want and same_author(author, names):
            cover = d.get("cover_i")
            return Work(
                key=d.get("key") or "",
                title=d.get("title") or "",
                authors=names,
                year=str(d["first_publish_year"]) if d.get("first_publish_year") else None,
                cover_url=OPEN_LIBRARY_COVER.format(cover) if cover else None,
            )
    return None


def lookup_elsewhere(meta: dict[str, str], seconds: float) -> OtherLookup:
    """LibriVox's recording and Open Library's work for a book Audible lacks."""
    author = "" if placeholder_author(meta["artist"]) else meta["artist"]
    out = OtherLookup()
    out.recording, out.confirmed = find_recording(meta["title"], author, seconds)
    if out.recording:
        r = out.recording
        out.notes.append(
            f"LibriVox #{r.id} runs {fmt_time(r.seconds)}, yours {fmt_time(seconds)}"
            + ("" if out.confirmed else ": another recording, so its readers aren't used")
        )
    out.work = find_work(meta["title"], author)
    return out


def apply_elsewhere(
    lk: OtherLookup,
    meta: dict[str, str],
    extra: dict[str, str],
    explicit: set[str],
    local_tags: dict[str, str],
) -> list[str]:
    """Fill gaps from LibriVox and Open Library (never replacing what the
    files' tags say, but for an author they only abbreviate). Returns the
    names of the fields changed."""
    changed: list[str] = []

    def put(fld: str, value: str | None, *, when: bool = True) -> bool:
        if value and when and fld not in explicit:
            changed.append(fld)
            return True
        return False

    rec, work = lk.recording, lk.work
    authors = ", ".join(rec.authors if rec and rec.authors else work.authors if work else [])
    local = meta["artist"]
    if (
        authors
        and authors != local
        and put(
            "author",
            authors,
            when=placeholder_author(local)
            or set(norm(local).split()) <= set(norm(authors).split()),
        )
    ):
        meta["artist"] = meta["album_artist"] = authors
    if rec and lk.confirmed:
        readers = rec.readers if len(rec.readers) <= 3 else ["LibriVox Volunteers"]
        if put("narrator", ", ".join(readers), when=not extra.get("narrator")):
            meta["composer"] = extra["narrator"] = ", ".join(readers)
        if put("publisher", "LibriVox", when=not extra.get("publisher")):
            extra["publisher"] = "LibriVox"
    if rec and put("description", rec.description, when=len(meta.get("description", "")) < 200):
        meta["description"] = meta["synopsis"] = rec.description
    if rec and put("genre", rec.genre, when=not local_tags.get("genre")):
        meta["genre"] = rec.genre or ""
    if work and put("year", work.year, when="date" not in meta):
        meta["date"] = work.year or ""
    return changed


def librivox_titles(
    spec: str, meta: dict[str, str], seconds: float, found: OtherLookup | None
) -> tuple[list[str], list[float], str]:
    """Chapter titles from a LibriVox recording's sections (--chapter-titles
    librivox[:ID]), with each section's length, and where they came from."""
    book_id = spec.partition(":")[2]
    if book_id:
        rec = librivox_by_id(book_id)
    elif found and found.recording:
        rec = found.recording
    else:
        author = "" if placeholder_author(meta["artist"]) else meta["artist"]
        rec, _ = find_recording(meta["title"], author, seconds)
        if rec is None:
            raise LookupError(f"no LibriVox recording titled {meta['title']!r}")
    titles = [t or f"Section {i}" for i, (t, _) in enumerate(rec.sections, 1)]
    if not titles:
        raise LookupError(f"LibriVox #{rec.id} lists no sections")
    return titles, [s for _, s in rec.sections], f"LibriVox #{rec.id}"
