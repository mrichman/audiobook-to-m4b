"""Tags: reading them from the sources, cleaning titles, writing MP4 atoms."""

import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

lazy from mutagen.mp4 import MP4, MP4FreeForm

from .constants import FREEFORM, MP4_EXTS, PART_RE
from .transcribe import roman_to_int
from .util import common_prefix, first, norm

if TYPE_CHECKING:
    from .discovery import Track
    from .options import Options


NARRATOR_RE = re.compile(r"\b(?:narrated|read)\s+by[:\s]+([^.\n;]+)", re.IGNORECASE)
# "Series: Tarzan #1", "Series: The Expanse, Book 3", "Series: Discworld"
SERIES_RE = re.compile(
    r"\bseries\s*:\s*(?P<name>[^#\n;]+?)"
    r"(?:\s*(?:#|,?\s*(?:book|vol(?:ume)?\.?|part|no\.?)\s*)(?P<part>\d+(?:\.\d+)?))?"
    r"\s*(?:[.;\n]|$)",
    re.IGNORECASE,
)
UNABRIDGED_RE = re.compile(
    r"\s*(?:[\(\[]\s*(?:un)?abridged(?:\s+edition)?\s*[\)\]]"
    r"|[:\-–—]\s*(?:un)?abridged(?:\s+edition)?)\s*$",
    re.IGNORECASE,
)
# Only "(Unabridged)": "Abridged" says what the recording is, and stays in a title.
UNABRIDGED_ONLY_RE = re.compile(
    r"\s*(?:[\(\[]\s*unabridged(?:\s+edition)?\s*[\)\]]"
    r"|[:\-–—]\s*unabridged(?:\s+edition)?)\s*$",
    re.IGNORECASE,
)
# A download's bit rate after the title: "Excession (128kbps)", "[64k]".
BITRATE_RE = re.compile(r"(?i)\s*[\(\[]\s*\d{2,3}\s*k(?:bps|b/s|bit/s)?\s*[\)\]]\s*$")


# A series and number in front of the title: "The Stormlight Archive [04]
# Rhythm Of War", "Saga 01 - The Long Road", "Foundation Book II - Foundation
# and Empire", "The Expanse #3: Abaddon's Gate". Only with a bracket, a
# keyword or a leading zero: "Apollo 13 - ..." or "Catch-22: ..." are titles.
SERIES_TITLE_RE = re.compile(
    r"^(?P<series>.*?[^\W\d_].*?)[\s,_]*"
    r"(?:\[(?P<b>\d{1,3}(?:\.\d)?)\]\s*[-:–—.]?"
    r"|(?:#|\b(?:book|bk\.?|vol(?:ume)?\.?|no\.)\s*)(?P<k>\d{1,3}(?:\.\d)?|[IVXLC]+)\b\s*[-:–—.]"
    r"|(?P<z>0\d{1,2}(?:\.\d)?)\s*[-:–—.])"
    r"\s*(?P<title>\S.*)$",
    re.IGNORECASE,
)


def split_series_title(title: str, author: str = "") -> tuple[str, str | None, str | None]:
    """(title, series, number) from a title that leads with its series."""
    m = SERIES_TITLE_RE.match(title)
    if not m:
        return title, None, None
    series = m["series"].strip(" -–—:,._")
    # "Asimov - Foundation - Book 02 - ...": drop a leading author name.
    head, _, rest = series.partition(" - ")
    if rest and author:
        # "Asimov", "Isaac Asimov" or "J.N. Chaney, Terry Maggert" for J.N. Chaney
        first_author = norm(re.split(r"\s*(?:,|;|&|\band\b)\s*", head)[0])
        if first_author in (norm(author), norm(author.rsplit(maxsplit=1)[-1])):
            series = rest.strip()
    if len(re.findall(r"[^\W\d_]", series)) < 3:  # "F01 - Foundation"; letters of any alphabet
        return title, None, None
    num = m["b"] or m["k"] or m["z"]
    if num and not num[0].isdigit():
        num = str(roman_to_int(num.lower()) or "") or None
    elif num:
        num = str(float(num)).removesuffix(".0")
    return m["title"].strip(), series, num


# "Dune, Part III", "The Silmarillion - Volume II": a part counted in Roman numerals.
ROMAN_PART_RE = re.compile(r"(?i)^(?P<base>.*?)[\s_.,-]*(?:part|pt\.?|volume|vol\.?)\s*[ivxlc]+$")


def without_part(title: str, roman: bool = False) -> str:
    """A part's title without its part number: 'Long Road CD2' -> 'Long Road';
    with roman, also 'Dune, Part III' -> 'Dune'. Roman numerals only when
    the parts' titles differ: 'The Collected Stories - Vol III' names a book."""
    for rx in (PART_RE, ROMAN_PART_RE) if roman else (PART_RE,):
        if (m := rx.match(title)) and (base := m["base"].strip(" _.,-")):
            return base
    return title


def clean_title(title: str, abridged: bool = True) -> str:
    """The title without notes about the recording or the file: '(Unabridged)',
    '(62kbps)', and the ';' of a tagger that wrote 'Dune:; House Atreides'.
    abridged=False keeps '(Abridged)': for a title to write, not to compare."""
    notes = UNABRIDGED_RE if abridged else UNABRIDGED_ONLY_RE
    t = re.sub(r"\s*:\s*;\s*", ": ", title)
    while True:
        shorter = BITRATE_RE.sub("", notes.sub("", t))
        if shorter == t:
            break
        t = shorter
    return t.strip() or title


def sort_title(title: str) -> str:
    return re.sub(r"^(?:the|a|an)\s+", "", title, flags=re.IGNORECASE)


def author_sort(author: str) -> str:
    """'Edgar Rice Burroughs' -> 'Burroughs, Edgar Rice' (first author only)."""
    name = re.split(r"\s*(?:,|;|&|\band\b)\s*", author.strip())[0]
    parts = name.split()
    if len(parts) < 2:
        return name
    suffix: list[str] = []
    while len(parts) > 2 and re.fullmatch(r"(?i)(?:jr|sr|i{2,3}|iv|ph\.?d|m\.?d)\.?", parts[-1]):
        suffix.insert(0, parts.pop())
    return f"{' '.join([parts[-1], *suffix])}, {' '.join(parts[:-1])}"


def read_mp4_extras(path: Path) -> dict[str, str]:
    """Narrator, publisher, series and IDs stored as MP4 atoms."""
    try:
        # mutagen's MP4Tags is an untyped dict of atom name -> list of values
        tags = cast("dict[str, list[object]]", MP4(str(path)).tags or {})
    except Exception:
        return {}

    def text(key: str) -> str | None:
        v = tags.get(key)
        if not v:
            return None
        x = v[0]
        if isinstance(x, bytes):  # MP4FreeForm
            x = x.decode("utf-8", "replace")
        return str(x).strip() or None

    out = {
        "narrator": text("\xa9nrt"),
        "publisher": text("\xa9pub"),
        "series": text("\xa9mvn") or text(FREEFORM + "SERIES"),
        "series_part": text(FREEFORM + "SERIES-PART") or text("\xa9mvi"),
        "asin": text(FREEFORM + "ASIN"),
        "isbn": text(FREEFORM + "ISBN"),
    }
    return {k: v for k, v in out.items() if v}


def folder_author_title(name: str) -> tuple[str | None, str | None]:
    """(author, title) from an "Author - Title" folder name; (None, None) for
    one that isn't. The author ends at the first spaced dash: "Arthur C.
    Clarke - 2001 - A Space Odyssey" is Clarke's "2001 - A Space Odyssey"."""
    m = re.match(r"^(.+?)\s+-\s+(.+)$", name)
    if not m:
        return None, None
    return m.group(1).strip(), m.group(2).strip()


def build_metadata(
    tracks: list[Track], d: Path, args: Options
) -> tuple[dict[str, str], dict[str, str]]:
    """Return (tags ffmpeg writes, extra atoms written afterwards with mutagen)."""
    t = tracks[0].tags
    atoms = read_mp4_extras(tracks[0].path) if tracks[0].path.suffix.lower() in MP4_EXTS else {}

    dir_author, dir_title = folder_author_title(d.name)  # a fallback for missing tags

    title = args.title or first(t, "album") or dir_title or d.name
    if args.strip_part:  # merging the parts of a split book
        title = without_part(title, roman=len({tr.tags.get("album") for tr in tracks}) > 1)
    if args.clean_title:
        title = clean_title(title, abridged=False)
    author = (
        args.author
        or first(t, "album_artist", "albumartist", "artist")
        or dir_author
        or args.author_fallback
        or "Unknown Author"
    )
    title_series = title_part = None
    if not args.title and not args.raw_title:
        title, title_series, title_part = split_series_title(title, author)
    comment = first(t, "comment", "description", "synopsis") or ""
    description = args.description or first(t, "description", "synopsis") or comment

    narrator = (
        args.narrator or atoms.get("narrator") or first(t, "narrator", "composer", "performer")
    )
    if not narrator:
        m = NARRATOR_RE.search(comment) or NARRATOR_RE.search(description)
        if m:
            narrator = m.group(1).strip()

    # Not creation_time: that's when the file was made (a rip), not the book.
    year = args.year or first(t, "date", "year", "tdrc", "tyer")
    if year:
        m = re.search(r"\d{4}", year)
        year = m.group(0) if m else year

    meta = {
        "title": title,
        "album": title,
        "artist": author,
        "album_artist": author,
        "genre": args.genre or first(t, "genre") or "Audiobook",
        "media_type": "2",  # iTunes 'stik' = Audiobook
    }
    if narrator:
        meta["composer"] = narrator  # convention used by Audiobookshelf, m4b-tool, etc.
    if year:
        meta["date"] = year
    # Drop a leading "Narrated by X." sentence; the narrator has its own tag.
    description = re.sub(
        r"^\s*(?:narrated|read)\s+by[^.\n]*\.\s*", "", description, flags=re.IGNORECASE
    )
    if comment:
        meta["comment"] = comment
    for key in ("copyright", "language"):
        if first(t, key):
            meta[key] = t[key]

    # Series: command line, then atoms/tags, then a "Series: X #N" line.
    series = (
        args.series
        or atoms.get("series")
        or first(t, "series", "mvnm", "movementname")
        or title_series
    )
    part = (
        args.series_part
        or atoms.get("series_part")
        or first(t, "series-part", "series_part", "mvin", "movement")
        or title_part
    )
    for text in (description, comment):
        m = SERIES_RE.search(text) if text else None
        if m:
            series = series or m.group("name").strip(" ,")
            part = part or m.group("part")
            break
    if part:
        m = re.match(r"\d+(?:\.\d+)?", part.strip())
        part = m.group(0) if m else None
    description = SERIES_RE.sub("", description).strip()  # a series line isn't a description
    if description:
        meta["description"] = description
        meta["synopsis"] = description
    if series:
        meta["grouping"] = f"{series} #{part}" if part else series

    # Atoms ffmpeg's MP4 muxer can't write; added with mutagen after muxing.
    extra = {
        "narrator": narrator,
        "publisher": args.publisher
        or atoms.get("publisher")
        or first(t, "publisher", "label", "organization"),
        "series": series,
        "series_part": part,
        "asin": args.asin or atoms.get("asin") or first(t, "asin", "audible_asin"),
        "isbn": atoms.get("isbn") or first(t, "isbn"),
    }
    return meta, {k: v for k, v in extra.items() if v}


def add_sort_tags(meta: dict[str, str], extra: dict[str, str]) -> None:
    """Sort keys, written with mutagen (ffmpeg's MP4 muxer drops them)."""
    extra["sort_name"] = extra["sort_album"] = sort_title(meta["title"])
    extra["sort_artist"] = extra["sort_album_artist"] = author_sort(meta["artist"])


def file_chapter_titles(tracks: list[Track], mode: str) -> list[str]:
    """One title per file."""
    n = len(tracks)
    numbered = [f"Chapter {i}" for i in range(1, n + 1)]

    tag_titles = [first(tr.tags, "title") for tr in tracks]
    tags_usable = all(tag_titles) and len(set(tag_titles)) == n

    # Filename with the prefix/suffix shared by every file removed.
    stems = [tr.path.stem for tr in tracks]
    names = strip_shared(stems)
    names_meaningful = any(map(has_words, names))

    if mode == "title":
        return [tt or numbered[i] for i, tt in enumerate(tag_titles)]
    if mode == "filename":
        return names
    if mode == "number":
        return numbered
    if tags_usable:
        # "The Stormlight Archive [01] The Way Of Kings [01-01]", ... -> "01-01",
        # but "Chapter 1: Dawn", ... keeps its "Chapter".
        tags = strip_shared([t or "" for t in tag_titles], min_words=2)  # all set: tags_usable
        # "02 - Chapter 1", "03 - Chapter 2": the track number adds nothing.
        if all(re.match(r"\d{1,3}\s*[-._]\s*\S", x) for x in tags):
            tags = [re.sub(r"^\d{1,3}\s*[-._]\s*", "", x) for x in tags]
        if any(map(has_words, tags)) and not just_numbering(tags):
            return tags
    if names_meaningful and not just_numbering(names):
        return names
    return numbered


def just_numbering(titles: list[str]) -> bool:
    """Titles that differ only in their numbers ("Oathbringer [01-01]",
    "Oathbringer [01-02]", ...), most of them, even when one file is named
    differently and kept the shared part from being stripped."""
    if len(titles) < 2:
        return False
    words = [tuple(re.findall(r"[a-z]+", t.lower())) for t in titles]
    return max(words.count(w) for w in set(words)) >= 0.8 * len(titles)


def has_words(s: str) -> bool:
    """Words, not a code like 'STORMLIGHT0402P05' or '01-02'."""
    return bool(re.search(r"(?<![A-Za-z0-9])[A-Za-z]{3,}(?![A-Za-z0-9])", s))


def strip_shared(strs: list[str], min_words: int = 0) -> list[str]:
    """Each string without the prefix and suffix they all share (a shared
    number such as '01'/'02' is kept). With min_words, only an affix that
    holds that many words is removed."""
    if len(strs) < 2:
        return list(strs)
    pre = re.sub(r"\d+$", "", common_prefix(strs))
    suf = re.sub(r"^\d+", "", common_prefix([s[::-1] for s in strs])[::-1])
    if len(re.findall(r"[A-Za-z]+", pre)) < min_words:
        pre = ""
    if len(re.findall(r"[A-Za-z]+", suf)) < min_words:
        suf = ""
    out = [s[len(pre) : len(s) - len(suf) if suf else None] for s in strs]
    return [re.sub(r"^[\s\-_.\[(]+|[\s\-_.\])]+$", "", x) or strs[i] for i, x in enumerate(out)]


def write_extra_atoms(path: Path, extra: dict[str, str]) -> None:
    """Add MP4 atoms that ffmpeg can't write."""
    mp4 = MP4(str(path))
    if mp4.tags is None:
        mp4.add_tags()
    tags = mp4.tags
    assert tags is not None

    def free(name: str, value: str) -> None:
        tags[FREEFORM + name] = [MP4FreeForm(value.encode("utf-8"))]

    for atom, key in (
        ("sonm", "sort_name"),
        ("soal", "sort_album"),
        ("soar", "sort_artist"),
        ("soaa", "sort_album_artist"),
    ):
        if extra.get(key):
            tags[atom] = [extra[key]]
    if extra.get("narrator"):
        tags["\xa9nrt"] = [extra["narrator"]]
    if extra.get("publisher"):
        tags["\xa9pub"] = [extra["publisher"]]
    if extra.get("series"):
        tags["\xa9mvn"] = [extra["series"]]
        free("SERIES", extra["series"])
        part = extra.get("series_part")
        if part:
            free("SERIES-PART", part)
            if float(part).is_integer():
                tags["\xa9mvi"] = [int(float(part))]
                tags["shwm"] = [1]  # show work/movement
    if extra.get("asin"):
        free("ASIN", extra["asin"])
    if extra.get("isbn"):
        free("ISBN", extra["isbn"])
    mp4.save()  # pyright: ignore[reportUnknownMemberType]  # mutagen: untyped
