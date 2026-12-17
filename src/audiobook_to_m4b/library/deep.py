"""A deep damage scan (--audit --deep): every file decoded to the end.

The ordinary audit only notices files that won't open. Decoding finds damage
inside files that do: frames the decoder rejects, and audio that stops short
of the length the file's header gives (a download cut off after the header
was written). Results are remembered by path, size and modification time, so
a later run decodes only new or changed files.
"""

import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time
lazy from concurrent.futures import ThreadPoolExecutor, as_completed

from ..constants import PROBE_WORKERS, STATE_DIR
from ..output import say
from ..probe import audit_probe
from ..state import read_json, update_json
from ..util import fmt_span, fmt_time, run

if TYPE_CHECKING:
    from ..library.audit import LibBook

# Messages that say nothing about the audio itself.
NOISE = ("Estimating duration from bitrate", "codec frame size is not set")
SHORT_BY = 2.0  # seconds; or 1% of the length, whichever is more
SAVE_EVERY = 60.0  # seconds between saves of the results during a long scan


def deep_cache_file() -> Path:
    return STATE_DIR.expanduser() / "deep.json"


def load_results() -> dict[str, dict[str, Any]]:
    return read_json(deep_cache_file())


def save_results(fresh: dict[str, dict[str, Any]]) -> None:
    """Add results decoded by this run to the file, beside what other runs
    saved since this one read it."""
    update_json(deep_cache_file(), lambda data: data.update(fresh))


def decode_check(path: Path) -> dict[str, Any]:
    """Decode a file's first audio stream to nothing: the error messages, and
    how much audio came out."""
    out = run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-progress", "pipe:1",
         "-nostats", "-i", str(path), "-map", "0:a:0", "-f", "null", "-"]
    )  # fmt: skip
    times = [int(m) for m in re.findall(r"(?m)^out_time_us=(\d+)$", out.stdout)]
    errors = [
        re.sub(r"^\[[^\]]*\]\s*", "", ln.strip())  # "[mp3 @ 0x12a] Header missing"
        for ln in out.stderr.splitlines()
        if ln.strip() and not any(n in ln for n in NOISE)
    ]
    return {
        "decoded": max(times, default=0) / 1e6,
        "errors": len(errors),
        "first": errors[0][:200] if errors else "",
        "rc": out.returncode,
    }


def verdict(r: dict[str, Any]) -> str | None:
    """What's wrong with a file, from its decode result; None if nothing."""
    header, decoded = r.get("header") or 0.0, r["decoded"]
    if r["rc"] != 0 and not decoded:
        return f"won't decode ({r['first'] or 'ffmpeg failed'})"
    bits: list[str] = []
    if header and decoded < header - max(SHORT_BY, header / 100):
        bits.append(f"stops at {fmt_time(decoded)} of {fmt_time(header)}")
    if r["errors"]:
        bits.append(f"{r['errors']} decode error(s): {r['first']}")
    return "; ".join(bits) or None


def key_of(f: Path) -> tuple[str, int, int]:
    st = f.stat()
    return str(f.resolve()), st.st_size, int(st.st_mtime)


def deep_scan(books: list[LibBook]) -> None:
    """Decode every audio file of the books not already known to be damaged,
    adding a 'corrupt' problem to each book with a file that fails."""
    results = load_results()
    files: list[tuple[LibBook, Path]] = [
        (b, f)
        for b in books
        if not b.has("damaged", "unreadable")
        for f in b.files
        if not b.info.get(f, {}).get("video")
    ]
    todo: list[tuple[Path, tuple[str, int, int]]] = []
    for _, f in files:
        try:
            k = key_of(f)
        except OSError:
            continue
        r = results.get(k[0])
        if not (r and r.get("size") == k[1] and r.get("mtime") == k[2]):
            todo.append((f, k))
    remembered = len(files) - len(todo)
    say(
        f"Decoding {len(todo)} file(s) to the end for --deep"
        + (f" ({remembered} remembered from earlier runs)" if remembered else "")
        + " ..."
    )

    book_of = {f: b for b, f in files}

    def check(item: tuple[Path, tuple[str, int, int]]) -> tuple[str, dict[str, Any]]:
        f, (k, size, mtime) = item
        header = (book_of[f].info.get(f) or audit_probe(f)).get("duration") or 0.0
        return k, {"size": size, "mtime": mtime, "header": header, **decode_check(f)}

    lock = threading.Lock()
    fresh: dict[str, dict[str, Any]] = {}  # decoded by this run: what's saved
    started = last_save = last_note = time.monotonic()
    done = 0
    try:
        with ThreadPoolExecutor(PROBE_WORKERS) as pool:
            futures = [pool.submit(check, item) for item in todo]
            try:
                for fut in as_completed(futures):
                    k, r = fut.result()
                    with lock:
                        results[k] = fresh[k] = r
                    done += 1
                    now = time.monotonic()
                    if now - last_note >= 30 and done < len(todo):
                        left = (now - started) / done * (len(todo) - done)
                        say(f"  {done}/{len(todo)} decoded, about {fmt_span(left)} left")
                        last_note = now
                    if now - last_save >= SAVE_EVERY:
                        save_results(fresh)
                        last_save = now
            except BaseException:
                for fut in futures:
                    fut.cancel()
                raise
    finally:
        if todo:
            save_results(fresh)  # an interrupted scan picks up where it stopped

    for b in books:
        bad: list[str] = []
        for f in b.files:
            try:
                k, size, mtime = key_of(f)
            except OSError:
                continue
            r = results.get(k)
            if r and r.get("size") == size and r.get("mtime") == mtime and (why := verdict(r)):
                bad.append(f"{f.name}: {why}")
        if bad:
            b.problems.append(
                (
                    "corrupt",
                    "; ".join(bad[:2]) + (f"; and {len(bad) - 2} more" if len(bad) > 2 else ""),
                )
            )
