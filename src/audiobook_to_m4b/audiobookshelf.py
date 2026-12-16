"""Audiobookshelf: scanning, finding items and syncing chapters."""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time
lazy import unicodedata
lazy import urllib.error
lazy import urllib.parse

from .constants import LIBRARY_ARCHIVE
from .net import http_get, http_json
from .output import say, warn
from .util import json_obj, run

if TYPE_CHECKING:
    from .options import Options


@dataclass
class AbsServer:
    url: str
    headers: dict[str, str]
    library: dict[str, Any]
    _items: list[dict[str, Any]] | None = field(default=None, repr=False)
    _items_at: float = 0.0

    # A server busy scanning a large library can stall a request for a minute
    # or more; a time-out or a 5xx is tried again after 5, 15 and 45 s.
    RETRY_WAITS: tuple[int, ...] = (5, 15, 45)

    def _call(self, url: str, *, retry: bool = True, timeout: float = 60, **kw: Any) -> bytes:
        waits = self.RETRY_WAITS if retry else ()
        for attempt in range(len(waits) + 1):
            try:
                return http_get(url, timeout=timeout, **kw)
            except urllib.error.HTTPError as e:
                if e.code < 500 or attempt == len(waits):
                    raise
            except OSError:  # timed out, refused, reset
                if attempt == len(waits):
                    raise
            time.sleep(waits[attempt])
        raise AssertionError("unreachable")

    def get(self, path: str, *, timeout: float = 60, **params: str) -> dict[str, Any]:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        return json.loads(
            self._call(f"{self.url}{path}{query}", headers=self.headers, timeout=timeout)
        )

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else b""
        # Adding a bookmark twice makes two: not tried again.
        retry = not (method == "POST" and path.endswith("/bookmark"))
        raw = self._call(
            f"{self.url}{path}",
            data=data,
            method=method,
            retry=retry,
            headers={**self.headers, "Content-Type": "application/json"},
        )
        return json.loads(raw) if raw.strip().startswith(b"{") else {}

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request("POST", path, body)

    def items(self, max_age: float = 30) -> list[dict[str, Any]]:
        """The library's items (minified), listed at most once per max_age
        seconds: lookups for hundreds of books share one listing."""
        if self._items is None or time.monotonic() - self._items_at > max_age:
            self._items = self.get(
                f"/api/libraries/{self.library['id']}/items", limit="0", minified="1", timeout=180
            )["results"]
            self._items_at = time.monotonic()
        assert self._items is not None
        return self._items


def abs_connect(args: Options, outputs: list[Path]) -> AbsServer | None:
    """The Audiobookshelf library the new files went into."""
    url = (args.abs_url or "").rstrip("/")
    token = args.abs_token or os.environ.get("ABS_TOKEN")
    if not url or not token:
        warn("--abs-scan needs --abs-url and --abs-token (or ABS_TOKEN)")
        return None
    hdr = {"Authorization": f"Bearer {token}"}
    libs = http_json(f"{url}/api/libraries", headers=hdr).get("libraries", [])
    lib = None
    if args.abs_library:
        want = args.abs_library.casefold()
        lib = next(
            (x for x in libs if want in (x.get("id", "").casefold(), x.get("name", "").casefold())),
            None,
        )
    if lib is None:
        paths = [str(p.resolve()) for p in outputs]
        lib = next(
            (
                x
                for x in libs
                for f in x.get("folders", [])
                if any(p.startswith(f.get("fullPath", "\0")) for p in paths)
            ),
            None,
        )
    if lib is None and len(libs) == 1:
        lib = libs[0]
    if lib is None:
        warn(
            "couldn't tell which Audiobookshelf library to scan; set --abs-library to "
            f"one of: {', '.join(x.get('name', '?') for x in libs)}"
        )
        return None
    return AbsServer(url, hdr, lib)


def file_chapters(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """A file's title tag and chapters, as Audiobookshelf stores them."""
    info = json.loads(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_chapters",
                str(path),
            ]
        ).stdout
        or "{}"
    )
    title = json_obj(json_obj(info, "format"), "tags").get("title") or path.stem
    chapters = [
        {
            "id": i,
            "start": float(c["start_time"]),
            "end": float(c["end_time"]),
            "title": json_obj(c, "tags").get("title") or f"Chapter {i + 1}",
        }
        for i, c in enumerate(info.get("chapters", []))
    ]
    return title, chapters


def abs_item_for(srv: AbsServer, path: Path, title: str) -> dict[str, Any] | None:
    """The library item holding a local file, matched on its path below the
    library folder (the server sees the share under another name) and size.

    Paths are compared in one Unicode form, case ignored: the share and the
    server may spell "Barabási" with different code points. Found by
    searching for the title, or failing that (the search is fuzzy: "Mistborn
    1 - The Final Empire" finds nothing where "Final Empire" does) in the
    library's listing, shared between lookups (srv.items): a book not
    scanned yet is found once a later listing has it."""

    def key(s: str) -> str:
        return unicodedata.normalize("NFC", s).casefold()

    local = key(path.resolve().as_posix())
    folder = key(path.resolve().parent.as_posix())
    name = key(path.name)
    size = path.stat().st_size

    def holds(item: dict[str, Any]) -> bool:
        rel = key((item.get("relPath") or "").strip("/"))
        inside = local if item.get("isFile") else folder
        return bool(rel) and (inside == rel or inside.endswith("/" + rel))

    def check(item_id: str) -> dict[str, Any] | None:
        try:
            item = srv.get(f"/api/items/{item_id}", expanded="1")
        except urllib.error.HTTPError as e:
            if e.code == 404:  # removed since the listing was made
                return None
            raise
        if not holds(item):
            return None
        files = item.get("media", {}).get("audioFiles", [])
        if any(key(json_obj(f, "metadata").get("filename") or "") == name for f in files):
            return (
                item
                if any(json_obj(f, "metadata").get("size") == size for f in files)
                else {"stale": True, **item}
            )
        return None

    found = srv.get(f"/api/libraries/{srv.library['id']}/search", q=title, limit="25")
    for hit in found.get("book", []):
        if item := check(hit["libraryItem"]["id"]):
            return item
    for it in srv.items():
        if holds(it) and (item := check(it["id"])):
            return item
    return None


def chapters_match(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    return len(a) == len(b) and all(
        x.get("title") == y["title"] and abs(float(x.get("start", 0)) - y["start"]) < 0.01
        for x, y in zip(a, b)
    )


def abs_sync_chapters(srv: AbsServer, outputs: list[Path], timeout: float = 300) -> None:
    """Make Audiobookshelf's chapters match each new file.

    Audiobookshelf keeps the chapter list it stored for a book it already
    knows, even when a scan picks up a new file; this replaces it.
    """
    pending = {p: file_chapters(p) for p in outputs if p.exists()}
    deadline = time.monotonic() + timeout
    while pending:
        for path, (title, chapters) in list(pending.items()):
            item = abs_item_for(srv, path, title)
            if item is None or item.get("stale"):
                continue  # not scanned yet
            del pending[path]
            if chapters_match(item["media"].get("chapters") or [], chapters):
                say(f"Audiobookshelf: {title!r} chapters already match")
                continue
            srv.post(f"/api/items/{item['id']}/chapters", {"chapters": chapters})
            say(f"Audiobookshelf: {title!r} chapters updated to match the file ({len(chapters)})")
        if pending and time.monotonic() > deadline:
            warn(
                "Audiobookshelf hasn't picked up "
                + ", ".join(t for t, _ in pending.values())
                + " yet; its chapters weren't checked"
            )
            return
        if pending:
            time.sleep(5)


def abs_forget_archived(srv: AbsServer, settle: float = 20) -> None:
    """Drop entries for files moved into the library's _replaced/ folder.

    Audiobookshelf's file watcher picks up files moved there even though the
    folder holds a .ignore, and a later scan doesn't always drop them. The
    DELETE removes only the entry; the files stay where they are.
    """
    time.sleep(settle)  # let the watcher catch up with the moves
    archived = [
        i for i in srv.items(max_age=0) if i.get("relPath", "").startswith(LIBRARY_ARCHIVE + "/")
    ]
    for i in archived:
        srv.request("DELETE", f"/api/items/{i['id']}")
    if archived:
        say(
            f"Audiobookshelf: removed {len(archived)} entry(ies) for files moved to "
            f"{LIBRARY_ARCHIVE}/"
        )


def abs_step(what: str, fn: Callable[..., object], *args: object) -> bool:
    """Run one Audiobookshelf step; a failure (after AbsServer's retries) is
    reported and the next step still runs. False if it failed."""
    try:
        fn(*args)
    except OSError as e:
        warn(f"Audiobookshelf: {what} failed ({e}); going on with the next step")
        return False
    else:
        return True


def abs_scan(args: Options, outputs: list[Path]) -> None:
    """Ask Audiobookshelf to rescan, then bring the new books' chapters in line."""
    try:
        srv = abs_connect(args, outputs)
    except OSError as e:
        warn(f"Audiobookshelf request failed ({e})")
        return
    if srv is None:
        return
    if abs_step("starting a scan", srv.post, f"/api/libraries/{srv.library['id']}/scan"):
        say(f"Audiobookshelf: scanning library {srv.library.get('name')!r}")
    if args.abs_sync_chapters:
        abs_step("matching chapters", abs_sync_chapters, srv, outputs)
    abs_step("removing entries for archived files", abs_forget_archived, srv)


# ---- Audiobookshelf: keep progress across moves ------------------------------


def abs_progress(srv: AbsServer, item_id: str) -> dict[str, Any] | None:
    try:
        return srv.get(f"/api/me/progress/{item_id}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
