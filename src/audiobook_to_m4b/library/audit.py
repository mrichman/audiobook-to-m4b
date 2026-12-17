"""Reading a library and finding books with problems (--audit)."""

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time
lazy import unicodedata

from .. import audible_files
from ..chapters import titles_say_nothing
from ..constants import (
    APPLE_DECODES,
    APPLE_PLAYABLE,
    COVER_NAMES,
    DISC_RE,
    IMAGE_EXTS,
    LIBRARY_ARCHIVE,
    MP4_EXTS,
)
from ..discovery import is_audio, skip_dir
from ..library.deep import deep_scan
from ..library.duplicates import print_duplicates, same_recordings, similar_titles, title_key
from ..library.fix import SERIES_BOOK_RE
from ..library.housekeeping import check_leftovers, print_housekeeping
from ..library.retitle import title_notes
from ..output import result, say
from ..probe import audit_probe
from ..util import (
    PLACEHOLDER_RE,
    file_size,
    fmt_time,
    image_size,
    is_collection,
    natural_key,
    norm,
    pmap,
)

if TYPE_CHECKING:
    from ..library.duplicates import Copy
    from ..library.housekeeping import Housekeeping
    from ..library.splits import Split


@dataclass
class Group:
    """One book among the audio files of a folder."""

    title: str | None
    author: str | None
    files: list[Path]


@dataclass
class LibBook:
    """A folder Audiobookshelf reads as one book, and what's wrong with it."""

    folder: Path
    files: list[Path]
    depth: int  # folders below the library root
    groups: list[Group] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)

    def has(self, *codes: str) -> bool:
        return any(c in codes for c, _ in self.problems)

    alac_bytes: int = 0  # rough size as ALAC, for the space estimate
    copied: bool = False  # AAC or ALAC all alike: a build copies the audio as it is
    seconds: float = 0.0  # rough length of the audio
    rate: int = 0
    channels: int = 0
    info: dict[Path, dict[str, Any]] = field(
        default_factory=dict
    )  # probe results of the files probed
    leftovers: list[Path] = field(default_factory=list)  # sources of the .m4b beside them
    cover_px: int = 0  # longer side of its best cover (embedded or folder)
    parts_blocker: str | None = None  # why its numbered .m4b parts aren't joined

    @property
    def built_bytes(self) -> int:
        """Rough size of the .m4b a fix would build."""
        return sum(map(file_size, self.files)) if self.copied else self.alac_bytes

    def fixable(self, mode: str = "playback") -> bool:
        """playback: fix only what won't play; all: also merge separate files."""
        if mode == "tags":
            return self.has("title-notes")
        codes = ("mp3-in-mp4", "codec", "audible") + (("separate",) if mode == "all" else ())
        if mode == "all" and not self.parts_blocker:
            codes += ("parts",)
        # Loose in an author folder or the library's top: only a single .m4b
        # is converted where it is; anything else would be named after the
        # folder ("Author.m4b"), so --organize moves it into a folder first.
        in_place = len(self.files) == 1 and self.files[0].suffix.lower() in MP4_EXTS
        # An .aax can't be opened without the account's key.
        locked = not audible_files.activation_bytes and any(map(audible_files.is_aax, self.files))
        # A part of a split book is merged with the others instead (--fix all).
        return (
            not locked
            and self.has(*codes)
            and not self.has("several-books", "mixed", "unreadable", "damaged", "split", "nested")
            and (in_place or not self.has("loose", "root"))
        )

    @property
    def needs_organizing(self) -> bool:
        return self.has("loose", "root", "nested")


PROBLEMS = {  # code: heading, in the order the audit lists them
    "damaged": "Damaged or incomplete (e.g. a download cut short); download it again",
    "corrupt": "Damaged audio inside files that open (found by --deep); download it again",
    "unreadable": "Can't be read from this computer (often a file name the network share "
    "mangles); skipped",
    "mp3-in-mp4": "Won't play in Apple Books or Absorb: MP3 audio inside an .m4b",
    "audible": "Audible's own format (.aa, .aax): plays only in Audible's app; --fix "
    "converts it (.aax needs activation_bytes)",
    "codec": "May not play on Apple devices",
    "several-books": "Several books in one folder (Audiobookshelf sees them as one book)",
    "loose": "Loose in an author folder (that folder becomes the book; another book "
    "added there would merge into it)",
    "root": "Loose at the top of the library",
    "mixed": "An .m4b next to separate audio files (leftover sources?)",
    "nested": "Audio of its own and other books in folders below it (Audiobookshelf "
    "shows them all as one book; move its own files into a folder)",
    "split": "One book split across folders (Audiobookshelf sees each part as a book; "
    "--fix all merges them)",
    "parts": "One book in numbered .m4b files (Part 1, Part 2, ...); --fix all joins them",
    "title-notes": "Notes in the title tags ('(Unabridged)', '(62kbps)'); --fix tags takes "
    "them out in place",
    "video": "Video files, not audio (left out of any .m4b made here)",
    "separate": "Separate audio files rather than one .m4b",
    "no-chapters": "No chapters",
    "chapter-titles": "Chapter titles that name no chapter (the book's title, and maybe a "
    "number); --fill takes Audible's",
    "no-cover": "No cover",
    "small-cover": "Small cover (under 600 px)",
    # Tags against the folders (Author/Title, Author/Series/N - Title); the
    # folders are what Audiobookshelf and these checks take as the truth.
    "meta-missing": "Tags missing (players show the file name or nothing)",
    "meta-title": "Title tag names another book than the folder",
    "meta-title-junk": "Title tag carries a number, the author, a year or download details",
    "meta-author": "Author tag doesn't name the author folder",
    "meta-collection-author": "Author tag only names the collection folder (--fill looks up "
    "the real author on Audible)",
    "meta-series": "Series tag doesn't match the Series/N - Title folders",
    "meta-description": "Description is only a name or a code, not a description",
}


def library_folders(root: Path) -> tuple[dict[Path, list[Path]], dict[Path, list[Path]]]:
    """Each folder Audiobookshelf would read as a book: its audio files and images."""
    units: dict[Path, list[Path]] = {}
    images: dict[Path, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted((x for x in dirnames if not skip_dir(here, x)), key=natural_key)
        audio = sorted(
            (here / f for f in filenames if is_audio(here / f)), key=lambda p: natural_key(p.name)
        )
        if not audio:
            continue
        owner = here.parent if here != root and DISC_RE.match(here.name) else here
        units.setdefault(owner, []).extend(audio)
    for d in units:
        images[d] = [
            f for f in d.iterdir() if f.suffix.lower() in IMAGE_EXTS and not f.name.startswith(".")
        ]
    return units, images


def classify(b: LibBook, info: dict[Path, dict[str, Any]], cover_px: int | None) -> None:
    b.info = {f: info[f] for f in b.files if f in info}
    damaged = [f for f in b.files if info.get(f, {}).get("damaged")]
    bad = [f for f in b.files if f in info and not info[f].get("ok") and f not in damaged]
    for code, files in (("damaged", damaged), ("unreadable", bad)):
        if files:
            b.problems.append(
                (
                    code,
                    ", ".join(
                        f.name
                        + (
                            f" ({info[f]['error']})"
                            if code == "damaged" and info[f].get("error")
                            else ""
                        )
                        for f in files[:2]
                    )
                    + (f" and {len(files) - 2} more" if len(files) > 2 else ""),
                )
            )
    videos = [f for f in b.files if info.get(f, {}).get("video")]
    if videos:
        b.problems.append(
            (
                "video",
                ", ".join(f.name for f in videos[:2])
                + (f" and {len(videos) - 2} more" if len(videos) > 2 else ""),
            )
        )
    files = [f for f in b.files if f not in videos]
    mp4 = [f for f in files if f.suffix.lower() in MP4_EXTS]
    other = [f for f in files if f not in mp4]
    loose = b.depth <= 1

    # Books are told apart by album tag (parts of one book share it); an .m4b
    # without one is a book of its own.
    by_book: dict[str | None, list[Path]] = {}
    for f in mp4:
        i = info.get(f, {})
        by_book.setdefault(i.get("album") or i.get("title") or f.stem, []).append(f)
    if other:
        if loose:
            for f in other:
                by_book.setdefault(info.get(f, {}).get("album"), []).append(f)
        else:
            album = info.get(other[0], {}).get("album") or b.folder.name
            by_book.setdefault(album, []).extend(other)
    for title, group in by_book.items():
        b.groups.append(Group(title, info.get(group[0], {}).get("artist"), group))
    if b.depth == 1:
        for g in b.groups:
            g.author = b.folder.name

    for f in mp4:
        codec = info.get(f, {}).get("codec")
        if codec == "mp3":
            b.problems.append(("mp3-in-mp4", f.name))
        elif codec and codec not in APPLE_DECODES:
            b.problems.append(("codec", f"{f.name}: {codec}"))
    audible = [f for f in other if audible_files.is_audible(f)]
    if audible:
        locked = not audible_files.activation_bytes and any(map(audible_files.is_aax, audible))
        b.problems.append(
            (
                "audible",
                ", ".join(f.name for f in audible[:2])
                + (f" and {len(audible) - 2} more" if len(audible) > 2 else "")
                + ("; set activation_bytes to convert it" if locked else ""),
            )
        )
        other = [f for f in other if f not in audible]  # their codec and count are beside the point
    if other:
        codec = info.get(other[0], {}).get("codec") or "?"
        if mp4:
            b.problems.append(("mixed", f"{len(other)} {codec} file(s) next to {mp4[0].name}"))
        else:
            b.problems.append(("separate", f"{len(other)} {codec} file(s)"))
            if codec not in ("mp3", "aac", "alac", "flac", "?"):
                b.problems.append(("codec", f"{codec} audio"))
    if len(b.groups) > 1:
        b.problems.append(
            ("several-books", ", ".join(g.title or "(untagged files)" for g in b.groups))
        )
    if b.depth == 1:
        b.problems.append(
            ("loose", ", ".join(f.name for f in b.files[:3]) + (" ..." if len(b.files) > 3 else ""))
        )
    elif b.depth == 0:
        b.problems.append(("root", ", ".join(f.name for f in b.files[:3])))
    # Each long .m4b that is a whole book (also where several books share a
    # folder); not the parts of a book stored as several .m4a files.
    whole = [g.files[0] for g in b.groups if len(g.files) == 1 and g.files[0] in mp4]
    for f in whole:
        i = info.get(f, {})
        if i.get("duration", 0) > 45 * 60 and i.get("chapters", 0) <= 1:
            b.problems.append(
                ("no-chapters", (f"{f.name}: " if len(files) > 1 else "") + fmt_time(i["duration"]))
            )
        elif titles_say_nothing(ts := i.get("chapter_titles") or [], i.get("album")):
            b.problems.append(
                (
                    "chapter-titles",
                    (f"{f.name}: " if len(files) > 1 else "")
                    + f"{len(ts)} chapters, {ts[0]!r}"
                    + (f" to {ts[-1]!r}" if ts[-1] != ts[0] else " each"),
                )
            )
    # ALAC of decoded speech runs at roughly 55% of 16-bit PCM.
    probed = [info[f] for f in files if f in info]
    if probed:
        i0 = probed[0]
        dur = sum(i.get("duration", 0) for i in probed) * len(files) / len(probed)
        b.seconds, b.rate, b.channels = dur, i0.get("rate") or 44100, i0.get("channels") or 1
        b.alac_bytes = int(dur * b.rate * b.channels * 2 * 0.55)
        kinds = {(i.get("codec"), i.get("rate"), i.get("channels")) for i in probed}
        b.copied = (
            len(kinds) == 1 and i0.get("codec") in APPLE_PLAYABLE and len(probed) == len(files)
        )
    if not files:
        return
    covers = [max(c) for f in files[:1] + mp4 if (c := info.get(f, {}).get("cover"))]
    if cover_px:
        covers.append(cover_px)
    b.cover_px = max(covers, default=0)
    if not covers:
        b.problems.append(("no-cover", ""))
    elif max(covers) < 600:
        b.problems.append(("small-cover", f"{max(covers)} px"))


def name_words(s: str | None) -> list[str]:
    """A name's words, accents folded: 'Albert-László Barabási' ->
    ['albert', 'laszlo', 'barabasi']."""
    s = unicodedata.normalize("NFKD", s or "")
    return re.findall(r"[a-z]+", "".join(c for c in s if not unicodedata.combining(c)).lower())


def names_author(tags: list[str], folder: str) -> bool:
    """Whether any of the tags names the author of the folder, by surname:
    'Sanderson, Brandon', 'Liu Cixin', 'Steve Blank, Bob Dorf' all name
    their folders ('Brandon Sanderson', 'Cixin Liu', 'Bob Dorf')."""
    want = [w for w in name_words(folder) if len(w) > 2]
    if not want:
        return True  # 'A.G.' and the like: nothing to go on
    return any(want[-1] in name_words(t) or all(w in name_words(t) for w in want) for t in tags)


# Download details in a name: "64k", "06.51.18", "{194mb}", "(AudiBoi.com)".
RIP_DETAILS_RE = re.compile(
    r"\{[^}]*\}|\b\d{2,3}k\b|\b\d{1,2}\.\d\d\.\d\d\b|\([^()]*\.com\)", re.IGNORECASE
)
# A folder that holds one version of the book named by the folder above it.
VERSION_DIR_RE = re.compile(
    r"(?i)^(?:(?:un)?abridged|new|old|original|version|edition|"
    r"m4b|mp3|files|audio|[\s\-_.()\d])+$"
)


def same_book_title(tag: str, folder: str, author: str) -> bool:
    """Whether a title tag and a folder name name one book, allowing for a
    series around the title in either ("Star Wars: Light of the Jedi: The High
    Republic" / "02. The High Republic - Light of the Jedi"), a cut-off name,
    and download details."""
    tag, folder = RIP_DETAILS_RE.sub(" ", tag), RIP_DETAILS_RE.sub(" ", folder)
    ka, kb = title_key(tag, author), title_key(folder, author)
    if not ka or not kb or similar_titles(ka, kb):
        return True
    if min(len(ka), len(kb)) >= 20 and (ka.startswith(kb) or kb.startswith(ka)):
        return True  # one cut off ("... Master New Skills and I")

    def segments(s: str) -> list[str]:
        keys = [title_key(x, author) for x in re.split(r"\s+[-–—]\s+|\s*[:;,]\s*|-(?=\d)", s)]
        # A segment counts if it could be a title by itself, not just "Dune".
        return [k for k in keys if k and (len(k) >= 8 or " " in k)]

    fs, ts = segments(folder), segments(tag)
    if not fs:
        return True
    # The folder's last part is the book's title ("Series - 2 - Title"); or
    # its first is, followed by a narrator or note ("Title - Narrator").
    return any(similar_titles(fs[-1], t) for t in ts) or similar_titles(fs[0], ka)


# What doesn't belong in a title tag: "01. ", "12 - " (a list's numbering),
# "(narrated by X)", "[72kvbr44hzM4]" (a download's code), a ".m4b" ending.
TITLE_NUMBER_RE = re.compile(r"^\d{1,3}(?:\.\d+)?(?:\s*\.\s*|\s+[-–—_]\s+|\s*_\s*)(?=\S)")
TITLE_CREDIT_RE = re.compile(r"(?i)\s*[(\[](?:narrated|read) by [^)\]]*[)\]]")
TITLE_CODE_RE = re.compile(r"(?i)\s*\[(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{10,14}\]|\.m4[ab]\s*$")
YEAR_RE = re.compile(r"^(?:1[5-9]|20)\d\d$")
# "(Book 01)", "Book 3", "Vol. 2": a series' numbering between the series'
# name and the title ("Startrek Coda - (Book 01) - Moments Asunder")
TITLE_BOOK_NO_RE = re.compile(r"(?i)^[(\[]?(?:book|bk\.?|vol(?:ume)?\.?|part)\s*#?\d{1,3}[)\]]?$")


def title_junk(title: str, author: str, fallback: str) -> str | None:
    """The title without what doesn't belong in it, if anything doesn't:
    "12 - Do Androids Dream of Electric Sheep? - Philip K. Dick - 1968" ->
    "Do Androids Dream of Electric Sheep?"; "43.40 {641mb}" -> fallback (the
    folder's title) when nothing of a title is left. None if it's clean."""
    if not re.search(r"[^\W\d_]", title):
        return None  # all numbers is a title too ("11.22.63", "1984")
    t = TITLE_CODE_RE.sub("", TITLE_CREDIT_RE.sub("", title))
    ripped = bool(RIP_DETAILS_RE.search(t))
    t = re.sub(r"\s*\(\s*\)", "", RIP_DETAILS_RE.sub(" ", t))
    t = TITLE_NUMBER_RE.sub("", t.strip())
    segs = [x.strip() for x in re.split(r"\s+[-–—]\s+", t) if x.strip()]
    if (
        at := next((i for i, x in enumerate(segs[:-1]) if TITLE_BOOK_NO_RE.match(x)), None)
    ) is not None:
        segs = segs[at + 1 :]  # the title is what follows the number
    if len(segs) > 1:
        words = set(name_words(author))
        keep = [
            x
            for i, x in enumerate(segs)
            # a year after title and author ("Title - Author - 1968"), or
            # first in a ripped name ("1983 - The Robots of Dawn 64k"); not
            # "2001 - A Space Odyssey" or "The Tudors: 1485 - 1688"
            if not (
                YEAR_RE.match(x)
                and ((i == len(segs) - 1 and len(segs) >= 3) or (i == 0 and ripped))
            )
            and not (words and (w := {y for y in name_words(x) if len(y) > 1}) and w <= words)
        ]
        segs = keep or segs
    t = re.sub(r"\s{2,}", " ", " - ".join(segs)).strip(" -_,")
    same = re.sub(r"\s{2,}", " ", title).strip()
    if t == same:
        return None  # nothing taken out ("1984")
    if not re.search(r"[^\W\d_]", t):  # only numbers were left ("43.40 {641mb}")
        t = fallback
    return t if t and t != same else None  # the folder says the same ("11.22.63")


def check_metadata(b: LibBook, root: Path) -> None:
    """Compare a book's tags with its folders (report only)."""
    if (
        b.depth < 2
        or len(b.groups) != 1
        or b.has("damaged", "unreadable", "split", "several-books", "nested", "video")
    ):
        return
    g = b.groups[0]
    i = b.info.get(g.files[0])
    if not i or not i.get("ok"):
        return
    whole = g.files[0].suffix.lower() in MP4_EXTS and len(g.files) == 1
    rel = b.folder.relative_to(root).parts
    author = rel[0]
    title = (i.get("title") or i.get("album")) if whole else i.get("album")
    artists: list[str] = i.get("artists") or []

    missing = [
        what
        for what, v in (("title" if whole else "album (book title)", title), ("author", artists))
        if not v
    ]
    if missing:
        b.problems.append(("meta-missing", "no " + " or ".join(missing) + " tag"))

    m = SERIES_BOOK_RE.match(rel[-1]) if len(rel) == 3 else None
    folder_title = m["title"].strip() if m else rel[-1]
    if len(rel) >= 3 and VERSION_DIR_RE.match(rel[-1]):
        folder_title = rel[-2]  # ".../Heir to the Empire/New Version"
    coll = is_collection(author)
    if title and not same_book_title(title, folder_title, "" if coll else author):
        b.problems.append(("meta-title", f"tag {title!r}, folder {folder_title!r}"))
    if title and (clean := title_junk(title, "" if coll else author, folder_title)):
        b.problems.append(("meta-title-junk", f"tag {title!r}, better {clean!r}"))
    if coll:  # "Star Wars/..." is no author's folder: the tags can name anyone
        if artists and all(is_collection(a) or PLACEHOLDER_RE.match(a) for a in artists):
            b.problems.append(("meta-collection-author", f"tag {artists[0]!r}"))
    elif artists and not names_author(artists, author):
        b.problems.append(("meta-author", f"tag {artists[0]!r}, folder {author!r}"))

    if m:
        assert len(rel) == 3  # m is only set for Author/Series/N - Title
        series, part = i.get("series"), i.get("series_part")
        got_part = re.match(r"\d+(?:\.\d+)?", part or "")
        # No series tag is fine: Audiobookshelf reads the series from the
        # folders. A tag that says otherwise is what shows up wrong in players.
        if series and (
            not similar_titles(norm(series), norm(rel[1]))
            or (got_part and float(got_part[0]) != float(m["n"]))
        ):
            b.problems.append(
                ("meta-series", f"tag {series} #{part or '?'}, folders {rel[1]} #{m['n']}")
            )

    desc = (i.get("description") or "").strip()
    if desc and len(desc) < 80:
        d = norm(desc)
        names = {
            norm(x)
            for x in (title, i.get("album"), i.get("title"), g.files[0].stem, b.folder.name)
            if x
        }
        code = not re.search(r"[a-z]{3,}\s+[a-z]{3,}", desc.lower())  # no two words in a row
        if code or d in names or any(n and (n in d or d in n) for n in names):
            b.problems.append(("meta-description", repr(desc)))


def folders_below(folders: set[Path]) -> dict[Path, list[Path]]:
    """Each folder's folders (of the set) anywhere below it. Found from each
    folder's parents, not by comparing every pair: a library of 1,700 books
    made 2.9 million pairs, minutes of a NAS's time."""
    below: dict[Path, list[Path]] = {}
    for f in folders:
        for up in f.parents:
            if up in folders:
                below.setdefault(up, []).append(f)
    return below


def audit_library(root: Path, deep: bool = False) -> list[LibBook]:
    say(f"Reading the library at {root} ...")
    units, images = library_folders(root)
    books = [LibBook(d, files, len(d.relative_to(root).parts)) for d, files in units.items()]
    # Probe every container file, and the first of each folder of loose files
    # (all of them where several books may share a folder).
    targets: list[Path] = []
    for b in books:
        others = [f for f in b.files if f.suffix.lower() not in MP4_EXTS]
        targets += [f for f in b.files if f.suffix.lower() in MP4_EXTS]
        targets += others if b.depth <= 1 else others[:1]
    covers = {b.folder: find_cover_in(images.get(b.folder, [])) for b in books}
    say(f"Checking {len(targets)} file(s) in {len(books)} book folder(s) ...")
    probed = dict(zip(targets, pmap(audit_probe, targets)))
    sized = dict(
        zip([c for c in covers.values() if c], pmap(image_size, [c for c in covers.values() if c]))
    )
    for b in books:
        c = covers[b.folder]
        size = sized.get(c) if c else None
        classify(b, probed, max(size) if size else None)
    # A folder with audio of its own is one book to Audiobookshelf, which then
    # takes in every folder below it as well. (In an author folder that is
    # already reported as "loose".)
    check_leftovers([b for b in books if b.has("mixed")])
    below = folders_below({b.folder for b in books})
    for b in books:
        if b.depth >= 2:
            inner = sorted(below.get(b.folder, []), key=lambda f: natural_key(f.as_posix()))
            if inner:
                b.problems.append(
                    (
                        "nested",
                        f"{len(inner)} below: "
                        + ", ".join(f.relative_to(b.folder).as_posix() for f in inner[:3])
                        + (" ..." if len(inner) > 3 else ""),
                    )
                )
    for b in books:
        check_metadata(b, root)
        if notes := title_notes(b):
            b.problems.append(("title-notes", notes))
    if deep:
        deep_scan(books)
    return books


def find_cover_in(imgs: list[Path]) -> Path | None:
    if not imgs:
        return None
    for name in COVER_NAMES:
        for p in imgs:
            if p.stem.lower() == name:
                return p
    return max(imgs, key=file_size)


def would(books: list[LibBook], splits: Sequence[Split], hk: Housekeeping | None) -> dict[str, int]:
    """What --fix, --fix all, --organize and --clean would change."""
    mergeable = [sp for sp in splits if not sp.blocker]
    out: dict[str, int] = {}
    for mode in ("playback", "all"):
        todo = [b for b in books if b.fixable(mode)]
        if mode == "all":
            todo += [b for sp in mergeable for _, b in sp.parts]
        out[f"fix_{mode}"] = len(todo)
        size = sum(b.built_bytes - sum(map(file_size, b.files)) for b in todo)
        out[f"fix_{mode}_extra_bytes"] = max(size, 0)
    out["fix_tags"] = sum(1 for b in books if b.fixable("tags"))
    out["merge"] = len(mergeable)
    out["merge_folders"] = sum(len(sp.parts) for sp in mergeable)
    out["organize"] = sum(1 for b in books if b.needs_organizing)
    if hk:
        out["clean"] = (
            len(hk.empty) + len(hk.junk) + len(hk.partials) + sum(1 for b in books if b.leftovers)
        )
    return out


# --json's layout. Raised when a field is renamed, removed or changes meaning,
# so scripts reading the output can tell; adding fields doesn't raise it.
JSON_SCHEMA = 1


def audit_json(
    books: list[LibBook],
    root: Path,
    splits: Sequence[Split] = (),
    dupes: Sequence[list[Copy]] = (),
    hk: Housekeeping | None = None,
) -> dict[str, Any]:
    """The audit as data (--json), for tracking a library over time."""

    def rel(p: Path) -> str:
        return p.relative_to(root).as_posix() or "."

    def book(b: LibBook) -> dict[str, Any]:
        codecs = sorted({i["codec"] for i in b.info.values() if i.get("codec")})
        return {
            "folder": rel(b.folder),
            "files": len(b.files),
            "seconds": round(b.seconds, 1),
            "bytes": sum(map(file_size, b.files)),
            "codecs": codecs,
            "cover_px": b.cover_px,
            "problems": [{"code": c, "detail": m} for c, m in b.problems],
            "fixable": {"playback": b.fixable("playback"), "all": b.fixable("all")},
        }

    authors = {b.folder.relative_to(root).parts[0] for b in books if b.depth >= 1}
    counts = {c: n for c in PROBLEMS if (n := sum(b.has(c) for b in books))}
    return {
        "schema": JSON_SCHEMA,
        "library": str(root),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "summary": {
            "books": len(books),
            "authors": len(authors),
            "seconds": round(sum(b.seconds for b in books), 1),
            "bytes": sum(file_size(f) for b in books for f in b.files),
            "problems": counts,
            "would": would(books, splits, hk),
        },
        "problems": dict(PROBLEMS),
        "books": [book(b) for b in books],
        "splits": [
            {
                "title": sp.base,
                "dest": rel(sp.dest),
                "parts": [{"part": n, "folder": rel(b.folder)} for n, b in sp.parts],
                "blocker": sp.blocker,
            }
            for sp in splits
        ],
        "duplicates": [
            {
                "same_recording": bool(same_recordings(g)),
                "copies": [
                    {
                        "label": c.label,
                        "seconds": round(c.seconds, 1),
                        "exact": c.exact,
                        "files": len(c.files),
                        "bytes": sum(map(file_size, c.files)),
                    }
                    for c in g
                ],
            }
            for g in dupes
        ],
        "housekeeping": {
            "empty": [rel(d) for d in hk.empty],
            "kept": [{"folder": rel(d), "holds": what} for d, what in hk.kept],
            "junk": [rel(p) for p in hk.junk],
            "partials": [rel(p) for p in hk.partials],
            "programs": [rel(p) for p in hk.programs],
            "audible": [rel(p) for p in hk.audible],
            "hiding": [
                {"folder": rel(d), "ebook": e, "home": rel(home) if home else None}
                for d, ebooks in hk.hiding
                for e, home in ebooks
            ],
        }
        if hk
        else None,
    }


def print_audit(
    books: list[LibBook],
    root: Path,
    splits: Sequence[Split] = (),
    dupes: Sequence[list[Copy]] = (),
    hk: Housekeeping | None = None,
) -> None:
    authors = {b.folder.relative_to(root).parts[0] for b in books if b.depth >= 1}
    result(f"\nLibrary: {root}: {len(books)} book folder(s), {len(authors)} author folder(s)")
    for code, heading in PROBLEMS.items():
        hits = [(b, msg) for b in books for c, msg in b.problems if c == code]
        if not hits:
            continue
        result(f"\n{heading}: {len(hits)}")
        for b, msg in hits:
            where = b.folder.relative_to(root).as_posix() or "."
            result(f"  {where}" + (f"  [{msg}]" if msg else ""))
    print_duplicates(list(dupes))
    if hk:
        print_housekeeping(hk, root)
    w = would(books, splits, hk)
    result()
    for mode, what in (("playback", "--fix"), ("all", "--fix all")):
        n, size = w[f"fix_{mode}"], w[f"fix_{mode}_extra_bytes"]
        merged = (
            f" (merging {w['merge']} split book(s) from {w['merge_folders']} folders)"
            if mode == "all" and w["merge"]
            else ""
        )
        result(
            f"{what} would rebuild {n} book(s){merged} as one .m4b each, in place, "
            f"needing about {size / 1e9:,.0f} GB more space"
        )
    result(f"--fix tags would take the notes out of {w['fix_tags']} book(s)' titles, in place")
    result(
        f"--organize would move the books in {w['organize']} folder(s) into folders of their own"
    )
    if hk:
        result(f"--clean would move {w['clean']} leftover item(s) to {LIBRARY_ARCHIVE}/")
