"""Chapter titles from the book's text on Project Gutenberg."""

import re
lazy import urllib.error
lazy import urllib.parse
lazy import urllib.request
lazy from xml.etree import ElementTree

from .metadata import clean_title
from .net import http_get
from .util import norm

# ---- Project Gutenberg ----------------------------------------------------

_UNITS = "one|two|three|four|five|six|seven|eight|nine"
_TEENS = "ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
_SPELLED = rf"(?:{_TENS})(?:[- ](?:{_UNITS}))?|{_TEENS}|{_UNITS}"
# "CHAPTER IV.", "Chapter 12: Title", "Chapter Twenty-One". The word must be
# capitalized: a wrapped prose line can begin with a lower-case "chapter".
HEADING_RE = re.compile(
    rf"^[ \t]*(?:CHAPTER|Chapter)[ \t]+((?i:[ivxlcdm]+|\d+|{_SPELLED}))\b"
    r"[ \t]*[.:\-—]?[ \t]*(.*)$",
    re.MULTILINE,
)


def gutenberg_id(title: str, author: str) -> str | None:
    query = urllib.parse.urlencode({"query": f"{norm(title)} {norm(author)}".strip()})
    # Expat (2.4.1+, which Python requires) refuses entity expansion attacks,
    # and ElementTree never fetches external entities.
    root = ElementTree.fromstring(  # noqa: S314
        http_get(f"https://www.gutenberg.org/ebooks/search.opds/?{query}")
    )
    atom = "{http://www.w3.org/2005/Atom}"
    for entry in root.iter(f"{atom}entry"):
        m = re.search(r"/ebooks/(\d+)\.opds$", entry.findtext(f"{atom}id") or "")
        if m and norm(entry.findtext(f"{atom}title")) == norm(clean_title(title)):
            return m.group(1)
    return None


def parse_text_chapters(text: str) -> tuple[list[str], list[int]]:
    """Chapter titles and word counts from a plain-text book."""
    m = re.search(r"\*\*\* ?START OF.*?\*\*\*", text)
    text = text[m.end() :] if m else text
    m = re.search(r"\*\*\* ?END OF", text)
    text = text[: m.start()] if m else text
    heads = list(HEADING_RE.finditer(text))
    if not heads:
        return [], []
    # A table of contents repeats the headings; keep the last run, which
    # starts at the last occurrence of the first chapter's number.
    first_num = heads[0].group(1).lower()
    last_run = max(i for i, h in enumerate(heads) if h.group(1).lower() == first_num)
    heads = heads[last_run:]
    titles, words = [], []
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[h.end() : end]
        title = h.group(2).strip()
        if not title:  # title on the next non-blank line, if it looks like one
            nxt = next((ln.strip() for ln in body.splitlines()[:6] if ln.strip()), "")
            if 0 < len(nxt) <= 70 and not nxt.endswith((",", ";")):
                title = nxt
        titles.append(title.rstrip(". ").strip())
        words.append(len(re.findall(r"[A-Za-z']+", body)))
    return titles, words


def gutenberg_titles(spec: str, meta: dict[str, str]) -> tuple[list[str], list[int], str]:
    gid = spec.partition(":")[2] or gutenberg_id(meta["title"], meta["artist"])
    if not gid:
        raise LookupError(f"no Project Gutenberg book titled {meta['title']!r}")
    text = http_get(f"https://www.gutenberg.org/cache/epub/{gid}/pg{gid}.txt", timeout=60).decode(
        "utf-8", errors="replace"
    )
    titles, words = parse_text_chapters(text)
    if not titles:
        raise LookupError(f"no chapter headings found in Gutenberg #{gid}")
    named = [f"Chapter {i}: {t}" if t else f"Chapter {i}" for i, t in enumerate(titles, 1)]
    return named, words, f"Project Gutenberg #{gid}"
