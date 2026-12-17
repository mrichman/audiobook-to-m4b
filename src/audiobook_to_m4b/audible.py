"""Audible's catalog and Audnexus: editions, metadata, covers and chapters."""

import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
lazy import difflib
lazy import html
lazy import time
lazy import urllib.parse

from .constants import STATE_DIR
from .metadata import clean_title
from .net import http_json
from .output import say
from .state import read_json, update_json
from .util import die, is_collection, norm, without_collection

if TYPE_CHECKING:
    from .options import Options
    from .transcribe import Credits


# The type checker can't call 3.15's frozendict yet (pyright ignore below).
AUDIBLE_DOMAINS = frozendict(
    {  # pyright: ignore[reportCallIssue]
        "us": "com",
        "uk": "co.uk",
        "ca": "ca",
        "au": "com.au",
        "de": "de",
        "fr": "fr",
        "it": "it",
        "es": "es",
        "jp": "co.jp",
        "in": "in",
    }
)
AUDIBLE_GROUPS = (
    "contributors,product_attrs,product_desc,product_extended_attrs,series,media,category_ladders"
)
GENERIC_ORG_WORDS = frozenset(
    [
        "audio",
        "audiobook",
        "audiobooks",
        "media",
        "inc",
        "incorporated",
        "llc",
        "ltd",
        "limited",
        "corp",
        "corporation",
        "co",
        "company",
        "publishing",
        "publishers",
        "publisher",
        "books",
        "productions",
        "production",
        "recordings",
        "recording",
        "studios",
        "studio",
        "group",
        "the",
        "and",
        "of",
        "presents",
    ]
)


def audible_get(region: str, path: str, params: dict[str, str]) -> dict[str, Any]:
    query = urllib.parse.urlencode(
        {**params, "response_groups": AUDIBLE_GROUPS, "image_sizes": "500,1024,2400"}
    )
    return http_json(
        f"https://api.audible.{AUDIBLE_DOMAINS[region]}/1.0/catalog/products{path}?{query}",
        timeout=20,
    )


def names_of(p: dict[str, Any], key: str) -> list[str]:
    people: list[dict[str, Any]] = p.get(key) or []
    return [a["name"] for a in people if a.get("name")]


def edition_authors(p: dict[str, Any]) -> list[str]:
    """An edition's authors as a tag should name them: without the people
    Audible lists for an introduction or foreword, and an anthology's dozens
    as 'Various Authors'."""
    role = re.compile(
        r"(?i)\s[-–—]\s*(?:introduction|foreword|afterword|contributor|"
        r"editor|translator)\b"
    )
    names = list(
        dict.fromkeys(a.strip() for a in names_of(p, "authors") if a.strip() and not role.search(a))
    )
    return ["Various Authors"] if len(names) > 4 else names


def org_tokens(s: str | None) -> set[str]:
    return set(norm(s).split()) - GENERIC_ORG_WORDS


def name_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def same_work(p: dict[str, Any], title: str, author: str) -> bool:
    online = {norm(clean_title(p.get("title") or ""))}
    if not author.strip():  # a collection's book: "Star Wars: Kenobi" is "Kenobi"
        online |= {norm(clean_title(x)) for x in without_collection(p.get("title") or "")}
    if norm(clean_title(title)) not in online:
        return False
    local = {w for w in norm(author).split() if len(w) > 2}
    online = set(norm(" ".join(names_of(p, "authors"))).split())
    return not local or bool(local & online)


def runtime_agrees(p: dict[str, Any], minutes: float) -> bool:
    rt = p.get("runtime_length_min") or 0
    return not rt or abs(rt - minutes) <= max(5.0, 0.03 * rt)


def same_edition(
    p: dict[str, Any], publisher: str | None, narrator: str | None, minutes: float
) -> str | None:
    """Why p is the same recording as the local files' tags say, or None.

    A matching publisher or narrator alone isn't enough: tags are often
    wrong, so the running time has to agree as well.
    """
    if not runtime_agrees(p, minutes):
        return None
    if org_tokens(publisher) & org_tokens(p.get("publisher_name")):
        return "publisher in tags matches"
    if narrator and any(norm(narrator) == norm(n) for n in names_of(p, "narrators")):
        return "narrator in tags matches"
    return None


def credits_edition(p: dict[str, Any], credits: Credits, minutes: float) -> tuple[int, str] | None:
    """How well p matches what the opening credits say: (score, reason)."""
    if not runtime_agrees(p, minutes):
        return None
    why: list[str] = []
    if credits.publisher and org_tokens(credits.publisher) & org_tokens(p.get("publisher_name")):
        why.append("publisher")
    if credits.narrator and any(
        name_similarity(credits.narrator, n) >= 0.6 for n in names_of(p, "narrators")
    ):
        why.append("narrator")
    if not why:
        return None
    return len(why), f"{' and '.join(why)} heard in the opening credits"


def describe(p: dict[str, Any], minutes: float) -> str:
    rt = p.get("runtime_length_min") or 0
    diff = f"{rt - minutes:+.0f} min vs yours" if rt else "runtime unknown"
    return (
        f"{p.get('asin')}  {', '.join(names_of(p, 'narrators')) or '?'} / "
        f"{p.get('publisher_name') or '?'} / {(p.get('release_date') or '?')[:4]} "
        f"/ {rt} min ({diff})"
    )


def choose_edition(cands: list[dict[str, Any]], minutes: float) -> dict[str, Any] | None:
    """Ask which edition the files are, if someone is at the terminal."""
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None
    say("\nWhich edition is this? (narrator / publisher / year / length)", always=True)
    for i, c in enumerate(cands, 1):
        say(f"  {i:2}. {describe(c, minutes)}", always=True)
    while True:
        try:
            ans = input(f"Pick 1-{len(cands)}, or Enter if none match: ").strip()
        except EOFError:
            say(always=True)
            return None
        if not ans:
            return None
        if ans.isdigit() and 1 <= int(ans) <= len(cands):
            return cands[int(ans) - 1]


# A review quote with its attribution, e.g. '"Gripping." --Stephen King' or
# '“Fans will eat this up.” — The Times'. Publishers lead descriptions with these.
BLURB_RE = re.compile(r'\A\s*[“"‘][^\n]{1,400}?[”"’]\s*(?:--|[—–-])\s*[^\n]{1,100}(?:\n|\Z)')


def strip_blurbs(text: str) -> str:
    """Drop review quotes from the start of a description."""
    while m := BLURB_RE.match(text):
        text = text[m.end() :]
    return text.strip()


def html_to_text(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|</p>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", s)).strip()


@dataclass
class Lookup:
    work: dict[str, Any] | None = None  # any matching title: author, series
    edition: dict[str, Any] | None = None  # confirmed recording: everything
    reason: str = ""
    authoritative: bool = False  # replaces local tags, not just fills gaps
    others: int = 0  # unconfirmed editions found


def lookup_online(
    args: Options,
    meta: dict[str, str],
    extra: dict[str, str],
    minutes: float,
    credits: Credits | None,
) -> Lookup:
    if args.asin:
        p: dict[str, Any] = audible_get(args.region, f"/{args.asin}", {}).get("product") or {}
        if not p.get("title"):
            die(f"ASIN {args.asin} not found on audible.{AUDIBLE_DOMAINS[args.region]}")
        return Lookup(work=p, edition=p, reason="--asin", authoritative=True)

    author = "" if placeholder_author(meta["artist"]) else meta["artist"]
    params = {
        "title": norm(clean_title(meta["title"])),
        "author": author,
        "num_results": "25",
        "products_sort_by": "Relevance",
    }
    if is_collection(author):  # "Star Wars" wrote nothing: search its titles
        del params["author"]
        params["keywords"] = author
        author = ""
    res = audible_get(args.region, "", params)
    cands = [p for p in res.get("products", []) if same_work(p, meta["title"], author)]
    if not cands:
        return Lookup(reason="no matching title found")
    # Closest running time first; it's the best tiebreaker between editions.
    cands.sort(key=lambda p: abs((p.get("runtime_length_min") or 1e9) - minutes))
    if credits:
        scored = [(s, p) for p in cands if (s := credits_edition(p, credits, minutes))]
        if scored:
            (_, why), p = max(scored, key=lambda sp: sp[0][0])
            return Lookup(work=p, edition=p, reason=why, authoritative=True)
    for p in cands:
        if why := same_edition(p, extra.get("publisher"), extra.get("narrator"), minutes):
            return Lookup(work=p, edition=p, reason=why)
    if picked := choose_edition(cands, minutes):
        return Lookup(work=picked, edition=picked, reason="picked", authoritative=True)
    work = next((c for c in cands if c.get("series")), cands[0])
    return Lookup(work=work, reason="edition not confirmed", others=len(cands))


# Author tags that name no one: rippers and stores put these in the artist field.
PLACEHOLDER_AUTHORS = frozenset(
    {
        "unknown author",
        "unknown",
        "unknown artist",
        "audiobook",
        "audiobooks",
        "audio book",
        "audio books",
        "various",
        "various artists",
        "author",
        "artist",
        "narrator",
    }
)


def placeholder_author(name: str) -> bool:
    return name.strip().casefold() in PLACEHOLDER_AUTHORS


def apply_lookup(
    lk: Lookup,
    meta: dict[str, str],
    extra: dict[str, str],
    explicit: set[str],
    local_tags: dict[str, str],
) -> list[str]:
    """Fill gaps from the lookup. Returns the names of fields it changed."""
    changed: list[str] = []

    def put(fld: str, value: str | None, *, when: bool = True) -> bool:
        if value and when and fld not in explicit:
            changed.append(fld)
            return True
        return False

    w = lk.work or {}
    authors = ", ".join(edition_authors(w))
    local_author = meta["artist"]
    # Replace a missing or abbreviated author ("Burroughs") with the full name,
    # and a collection's name ("Star Wars") once the edition is confirmed.
    if (
        authors
        and authors != local_author
        and put(
            "author",
            authors,
            when=placeholder_author(local_author)
            or set(norm(local_author).split()) <= set(norm(authors).split())
            or (is_collection(local_author) and lk.edition is not None),
        )
    ):
        meta["artist"] = meta["album_artist"] = authors
    if (series := (w.get("series") or [None])[0]) and put(
        "series", series.get("title"), when=not extra.get("series")
    ):
        extra["series"] = series["title"]
        if (seq := series.get("sequence")) and re.fullmatch(r"\d+(?:\.\d+)?", seq):
            extra["series_part"] = seq
        part = extra.get("series_part")
        meta["grouping"] = f"{extra['series']} #{part}" if part else extra["series"]

    e = lk.edition
    if not e:
        return changed
    chosen = lk.authoritative
    narrators = ", ".join(names_of(e, "narrators"))
    if put("narrator", narrators, when=chosen or not extra.get("narrator")):
        meta["composer"] = extra["narrator"] = narrators
    if put("publisher", e.get("publisher_name"), when=chosen or not extra.get("publisher")):
        extra["publisher"] = e["publisher_name"]
    if put("year", (e.get("release_date") or "")[:4], when=chosen or "date" not in meta):
        meta["date"] = e["release_date"][:4]
    # Your files' own description wins unless it's missing or a stub: even a
    # confirmed edition's is marketing copy, often led by review quotes.
    summary = strip_blurbs(html_to_text(e.get("publisher_summary") or ""))
    if put("description", summary, when=len(meta.get("description", "")) < 200):
        meta["description"] = meta["synopsis"] = summary
    ladders: list[dict[str, Any]] = e.get("category_ladders") or []
    genre = ladders[0]["ladder"][0]["name"] if ladders and ladders[0].get("ladder") else None
    if genre and put("genre", genre, when=not local_tags.get("genre")):
        meta["genre"] = genre
    if put("asin", e.get("asin"), when=chosen or not extra.get("asin")):
        extra["asin"] = e["asin"]
    return changed


def largest_image(p: dict[str, Any]) -> str | None:
    imgs: dict[str, str] = p.get("product_images") or {}
    return imgs[max(imgs, key=int)] if imgs else None


def audnexus_chapters(asin: str, region: str) -> dict[str, Any]:
    data = http_json(f"https://api.audnex.us/books/{asin}/chapters?region={region}", timeout=30)
    if not data.get("chapters"):
        raise LookupError(f"Audnexus has no chapter list for {asin}")
    return data


# ---- fill: chapters and covers from Audible ---------------------------------

LOOKUP_CACHE_DAYS = 30
_lookup_lock = threading.Lock()
_lookup_cache: dict[str, dict[str, Any]] | None = None
_lookup_new: set[str] = set()  # keys looked up by this run, not yet saved
LOOKUP_FIELDS = (
    "asin",
    "title",
    "subtitle",
    "authors",
    "narrators",
    "publisher_name",
    "runtime_length_min",
    "product_images",
    "release_date",
    "language",
)
# The language of the books each Audible store's library is taken to hold:
# an edition in another one (the US store sells 'Surgido das Sombras [Alien:
# Out of the Shadows]') is a translation, not the recording.
REGION_LANGUAGE = frozendict(
    {  # pyright: ignore[reportCallIssue]
        "us": "english",
        "uk": "english",
        "ca": "english",
        "au": "english",
        "de": "german",
        "fr": "french",
        "it": "italian",
        "es": "spanish",
        "jp": "japanese",
        "in": "english",
    }
)


def lookup_cache_file() -> Path:
    return STATE_DIR.expanduser() / "lookups.json"


def cached_search(region: str, title: str, author: str) -> list[dict[str, Any]]:
    """Audible's products for a title (and author), remembered for a month."""
    global _lookup_cache  # noqa: PLW0603 -- loaded on first use, under _lookup_lock
    key = f"{region}|{norm(title)}|{norm(author)}"
    with _lookup_lock:
        if _lookup_cache is None:
            _lookup_cache = read_json(lookup_cache_file())
        assert _lookup_cache is not None
        hit = _lookup_cache.get(key)
    # Results saved before languages were kept are looked up again.
    if (
        hit
        and time.time() - hit["t"] < LOOKUP_CACHE_DAYS * 86400
        and all("language" in p for p in hit["products"])
    ):
        return hit["products"]
    params = {"title": title, "num_results": "25", "products_sort_by": "Relevance"}
    if author:
        params["author"] = author
    res = audible_get(region, "", params).get("products", [])
    products = [
        {k: p[k] for k in LOOKUP_FIELDS if k in p} | {"language": p.get("language")} for p in res
    ]
    with _lookup_lock:
        assert _lookup_cache is not None  # loaded above
        _lookup_cache[key] = {"t": time.time(), "products": products}
        _lookup_new.add(key)
    return products


def save_lookup_cache() -> None:
    """Add this run's lookups to the cache file, keeping the newer result
    where another run looked the same book up meanwhile."""
    with _lookup_lock:
        if not _lookup_cache or not _lookup_new:
            return
        new = {k: _lookup_cache[k] for k in _lookup_new}
        _lookup_new.clear()

    def merge(data: dict[str, Any]) -> None:
        for k, v in new.items():
            prev = data.get(k)
            t = cast("dict[str, Any]", prev).get("t", 0) if isinstance(prev, dict) else 0
            if t <= v["t"]:
                data[k] = v

    update_json(lookup_cache_file(), merge)
