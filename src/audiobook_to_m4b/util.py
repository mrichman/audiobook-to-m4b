"""Small helpers shared by every part of the program."""

import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, NoReturn
lazy import itertools
lazy import math
lazy import shlex
lazy import time
lazy import unicodedata
lazy from concurrent.futures import ThreadPoolExecutor

from . import output, routing
from .constants import PROBE_WORKERS
from .routing import ROUTE
lazy from .audible_files import masked, with_key

# Top-level folders that hold a franchise written by many authors ("Star
# Wars"), not one author: from --collection-folder / collection_folders.
COLLECTIONS: set[str] = set()


def is_collection(name: str | None) -> bool:
    """Whether a name is one of the collection folders (case and accents as typed
    on either side don't matter)."""
    return bool(name) and unicodedata.normalize("NFC", name).strip().casefold() in COLLECTIONS


def without_collection(title: str) -> list[str]:
    """A title's parts once a collection's name is taken out: 'Star Wars:
    Kenobi' -> ['Kenobi'], 'Rogue Planet: Star Wars Legends' -> ['Rogue
    Planet'], 'Catalyst (Star Wars)' -> ['Catalyst']."""
    parts = [x.strip() for x in re.split(r"\s*[:()\[\]]\s*", title) if x.strip()]
    keep = [x for x in parts if not any(norm(c) and norm(c) in norm(x) for c in COLLECTIONS)]
    return keep if len(keep) < len(parts) else []


class BookError(Exception):
    """A book can't be converted; in batch mode the others carry on."""


def die(msg: str) -> NoReturn:
    raise BookError(msg)


_trace_ids = itertools.count(1)  # pairs a command with its result when they interleave


class Traced:
    """Wraps running an external command: run .cmd, which is the command
    given with the activation bytes added before each Audible .aax input
    (audible_files.with_key). With --debug, prints it as a line to paste into
    a shell (the key hidden), then how it ended and how long it took. Set .rc
    to the exit status before the block ends."""

    def __init__(self, cmd: Sequence[str | Path]) -> None:
        self.cmd: list[str] = with_key([str(c) for c in cmd])
        self.rc: int | None = None
        self.id: int = 0
        self.started: float = 0.0

    def __enter__(self) -> Traced:
        self.id = next(_trace_ids)
        if output.debug:
            output.trace(f"+ [{self.id}] {shlex.join(masked(self.cmd))}")
        self.started = time.monotonic()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if output.debug:
            how = "interrupted" if kind else f"exit {self.rc}"
            took = time.monotonic() - self.started
            name = Path(self.cmd[0]).name
            output.trace(f"  [{self.id}] {name}: {how}, {took:.2f} s")


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    with Traced(cmd) as t:
        # errors="replace": a file name the share mangled can put bytes that
        # aren't UTF-8 into ffmpeg's messages; they mustn't stop the run.
        r = subprocess.run(
            t.cmd, check=False, capture_output=True, encoding="utf-8", errors="replace"
        )
        t.rc = r.returncode
    return r


def pmap[T, R](fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    items = list(items)
    if len(items) <= 1:
        return [fn(x) for x in items]
    log = getattr(ROUTE, "log", None)  # a parallel build's helpers write to its log

    def call(x: T) -> R:
        ROUTE.log = log
        return fn(x)

    with ThreadPoolExecutor(max(2, PROBE_WORKERS // routing.builds_at_once)) as pool:
        return list(pool.map(call, items))


def natural_key(s: str) -> list[int | str]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


# Placeholders rippers write when they know nothing, e.g. Windows Media
# Player's "Unknown album (05/09/2016 09:37:38)".
PLACEHOLDER_RE = re.compile(
    r"(?i)^\s*(?:unknown(?:\s+(?:album|artist|author|title|genre))?"
    r"(?:\s*\(.*\))?|untitled|no title|various artists?)\s*$"
)


def json_obj(d: dict[str, Any], key: str) -> dict[str, Any]:
    """The JSON object at d[key]: empty when the key is missing or null."""
    return d.get(key) or {}


def tags_of(info: dict[str, Any]) -> dict[str, str]:
    """Merge format and audio-stream tags, lower-cased keys (format wins)."""
    tags: dict[str, object] = {}  # JSON: a tag's value is a string, but check
    for s in info.get("streams", []):
        if s.get("codec_type") == "audio":
            tags.update({k.lower(): v for k, v in s.get("tags", {}).items()})
    tags.update({k.lower(): v for k, v in info.get("format", {}).get("tags", {}).items()})
    # ID3 COMM/USLT frames come through with a language suffix ("comment-eng").
    for k in list(tags):
        base = re.sub(r"-[a-z]{3}$", "", k)
        if base != k:
            tags.setdefault(base, tags[k])
    return {
        k: v.strip()
        for k, v in tags.items()
        if isinstance(v, str) and v.strip() and not PLACEHOLDER_RE.match(v)
    }


def first(tags: dict[str, str], *keys: str) -> str | None:
    for k in keys:
        if tags.get(k):
            return tags[k]
    return None


def ffmeta_escape(s: str) -> str:
    # FFMETADATA: escape '=', ';', '#', '\' and newlines with a backslash.
    return re.sub(r"([=;#\\\n])", r"\\\1", s)


def split_long_chapters(
    chapters: list[tuple[float, float, str]], sample_rate: int
) -> list[tuple[float, float, str]]:
    """Cut chapters too long for the QuickTime chapter track into equal parts.

    The chapter track counts time in the audio's sample rate and stores each
    chapter's length in 32 bits, so at 44.1 kHz a chapter over about 13.5
    hours makes FFmpeg leave the whole track out, and Apple players then show
    no chapters. Parts stay under 12 hours (less at high sample rates).
    """
    limit = min(12 * 3600, 0.9 * (2**31 - 1) / (sample_rate or 44100))
    out: list[tuple[float, float, str]] = []
    for start, end, name in chapters:
        n = math.ceil((end - start) / limit)
        if n <= 1:
            out.append((start, end, name))
            continue
        step = (end - start) / n
        out += [
            (
                start + k * step,
                end if k == n - 1 else start + (k + 1) * step,
                f"{name} (part {k + 1} of {n})",
            )
            for k in range(n)
        ]
    return out


def common_prefix(strs: list[str]) -> str:
    if not strs:
        return ""
    lo, hi = min(strs), max(strs)
    i = 0
    while i < len(lo) and lo[i] == hi[i]:
        i += 1
    return lo[:i]


def fmt_time(sec: float) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def safe_name(s: str) -> str:
    s = re.sub(r"\s*:\s+", " - ", s)  # "She: A History" -> "She - A History"
    return re.sub(r'[/:\\?*"<>|]', "-", s).strip(" .") or "audiobook"


def norm(s: str | None) -> str:
    """Lower-case words only (letters and digits, of any alphabet), without
    parentheticals like '(Unabridged)' and without accents: "Brontë" gives
    "bronte" whether the ë is one code point or an e and a combining mark (as
    macOS may spell it), "Straße" "strasse", "Nesbø" "nesbø"."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s)
    return " ".join(re.findall(r"[^\W_]+", s.casefold()))


def image_size(path: Path) -> tuple[int, int] | None:
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    m = re.match(r"(\d+),(\d+)", out.stdout.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def file_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def fmt_span(sec: float) -> str:
    """'3 h 20 min', '45 min', '2 days 4 h'."""
    m = int(sec // 60)
    if m < 1:
        return "under a minute"
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} days {h} h"


def fmt_bytes(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"
