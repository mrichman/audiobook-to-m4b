"""Audiobookshelf: scanning, finding items, and syncing chapters and details."""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time
lazy import unicodedata
lazy import urllib.error
lazy import urllib.parse

from .constants import LIBRARY_ARCHIVE
from .metadata import read_mp4_extras
from .net import http_get, http_json
from .output import say, warn
from .util import json_obj, norm, run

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


def probe_book(path: Path) -> dict[str, Any]:
    return json.loads(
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


def file_chapters(
    path: Path, info: dict[str, Any] | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """A file's title tag and chapters, as Audiobookshelf stores them."""
    info = probe_book(path) if info is None else info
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


def file_details(path: Path, info: dict[str, Any]) -> dict[str, Any]:
    """The narrators, publisher, series, description and ASIN a file's tags
    give, as Audiobookshelf's book metadata holds them."""
    tags = {k.lower(): v for k, v in json_obj(json_obj(info, "format"), "tags").items()}
    atoms = read_mp4_extras(path)
    out: dict[str, Any] = {}
    if narrator := atoms.get("narrator") or tags.get("composer"):
        out["narrators"] = [n for n in re.split(r"\s*[,;&]\s*|\s+and\s+", narrator) if n]
    if atoms.get("publisher"):
        out["publisher"] = atoms["publisher"]
    if atoms.get("series"):
        out["series"] = {"name": atoms["series"], "sequence": atoms.get("series_part") or ""}
    if description := (tags.get("description") or tags.get("synopsis") or "").strip():
        out["description"] = description
    if atoms.get("asin"):
        out["asin"] = atoms["asin"]
    return out


def details_update(stored: dict[str, Any], details: dict[str, Any]) -> dict[str, Any]:
    """What to change in Audiobookshelf's metadata for a book so that it
    says what the file says. The narrators, publisher, series and ASIN are
    the file's (it was just written, from the sources and any lookup); its
    description only fills an empty one, as one Audiobookshelf matched may
    read better. The book stays in any other series it was put in."""
    out: dict[str, Any] = {}
    narrators: list[str] = stored.get("narrators") or []
    if (n := details.get("narrators")) and list(map(norm, narrators)) != list(map(norm, n)):
        out["narrators"] = n
    for key in ("publisher", "asin"):
        if (v := details.get(key)) and (stored.get(key) or "").strip() != v:
            out[key] = v
    if (v := details.get("description")) and not (stored.get("description") or "").strip():
        out["description"] = v
    if s := details.get("series"):
        have: list[dict[str, Any]] = stored.get("series") or []
        same = [x for x in have if norm(x.get("name")) == norm(s["name"])]
        if not same or (same[0].get("sequence") or "") != s["sequence"]:
            out["series"] = [
                {"name": x.get("name"), "sequence": x.get("sequence") or ""}
                for x in have
                if x not in same
            ] + [s]
    return out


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
    """Make Audiobookshelf's chapters match each new file."""
    abs_sync_files(srv, outputs, chapters=True, details=False, timeout=timeout)


def abs_sync_files(
    srv: AbsServer,
    outputs: list[Path],
    *,
    chapters: bool = True,
    details: bool = True,
    timeout: float = 300,
) -> None:
    """Make Audiobookshelf's chapters, and its narrators, publisher, series,
    description and ASIN (details_update), match each new file.

    Audiobookshelf keeps what it stored for a book it already knows, even
    when a scan picks up a new file, and reads no publisher or ASIN from an
    .m4b's tags; this sends them, once a scan has found the file.
    """
    pending: dict[Path, tuple[str, list[dict[str, Any]], dict[str, Any]]] = {}
    for p in outputs:
        if p.exists():
            info = probe_book(p)
            pending[p] = (*file_chapters(p, info), file_details(p, info) if details else {})
    deadline = time.monotonic() + timeout
    while pending:
        for path, (title, file_chs, facts) in list(pending.items()):
            item = abs_item_for(srv, path, title)
            if item is None or item.get("stale"):
                continue  # not scanned yet
            del pending[path]
            if chapters:
                if chapters_match(item["media"].get("chapters") or [], file_chs):
                    say(f"Audiobookshelf: {title!r} chapters already match")
                else:
                    srv.post(f"/api/items/{item['id']}/chapters", {"chapters": file_chs})
                    say(
                        f"Audiobookshelf: {title!r} chapters updated to match the file "
                        f"({len(file_chs)})"
                    )
            if change := details_update(json_obj(item["media"], "metadata"), facts):
                srv.request("PATCH", f"/api/items/{item['id']}/media", {"metadata": change})
                names = ", ".join(v for k, v in DETAIL_NAMES.items() if k in change)
                say(f"Audiobookshelf: {title!r} {names} set from the file")
        if pending and time.monotonic() > deadline:
            warn(
                "Audiobookshelf hasn't picked up "
                + ", ".join(t for t, _, _ in pending.values())
                + " yet; its chapters and details weren't checked"
            )
            return
        if pending:
            time.sleep(5)


# A book's metadata in Audiobookshelf, which may have been edited there.
BOOK_FIELDS = (
    "title",
    "subtitle",
    "authors",
    "narrators",
    "series",
    "genres",
    "publishedYear",
    "publisher",
    "description",
    "isbn",
    "asin",
    "language",
    "explicit",
    "abridged",
)


def plain_field(key: str, value: Any) -> Any:  # noqa: ANN401 -- any JSON value
    """A metadata value as an update sends it: authors and series by name
    (their ids belong to the library, not the item)."""
    if key not in ("authors", "series"):
        return value
    entries: list[dict[str, Any]] = value or []
    if key == "authors":
        return [{"name": a.get("name")} for a in entries]
    return [{"name": x.get("name"), "sequence": x.get("sequence") or ""} for x in entries]


def carried_details(old_media: dict[str, Any], new_media: dict[str, Any]) -> dict[str, Any]:
    """An update giving a moved book's new entry what its old one held: the
    new entry is read afresh from the files, so edits made in Audiobookshelf
    would be lost. Empty when there's nothing to change."""
    old, new = json_obj(old_media, "metadata"), json_obj(new_media, "metadata")
    meta = {
        k: plain_field(k, old[k])
        for k in BOOK_FIELDS
        if old.get(k) not in (None, "", []) and plain_field(k, old[k]) != plain_field(k, new.get(k))
    }
    body: dict[str, Any] = {"metadata": meta} if meta else {}
    if (tags := old_media.get("tags")) and tags != new_media.get("tags"):
        body["tags"] = tags
    return body


DETAIL_NAMES = frozendict(
    {  # pyright: ignore[reportCallIssue]
        "narrators": "narrator",
        "publisher": "publisher",
        "series": "series",
        "description": "description",
        "asin": "ASIN",
    }
)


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
    if args.abs_sync_chapters or args.abs_sync_details:
        abs_step(
            "matching chapters and details",
            lambda: abs_sync_files(
                srv, outputs, chapters=args.abs_sync_chapters, details=args.abs_sync_details
            ),
        )
    abs_step("removing entries for archived files", abs_forget_archived, srv)


# ---- Audiobookshelf: keep progress across moves ------------------------------


def abs_progress(srv: AbsServer, item_id: str) -> dict[str, Any] | None:
    try:
        return srv.get(f"/api/me/progress/{item_id}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
