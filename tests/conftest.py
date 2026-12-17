"""Shared fixtures: test audio and covers made with ffmpeg, and ways to run the program."""

import functools
import hashlib
import importlib
import io
import os
import pkgutil
import shutil
import subprocess
import types
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol, cast, final, override

import pytest
from hypothesis import settings
lazy from mutagen.mp4 import MP4, MP4Tags

import audiobook_to_m4b
from audiobook_to_m4b.cli import main
from audiobook_to_m4b.media import Probe
from audiobook_to_m4b.options import Options, parse_args
from audiobook_to_m4b.util import json_obj

# Property tests try 100 inputs each by default, which keeps the suite fast;
# `pytest --hypothesis-profile thorough tests/test_properties.py` tries many more.
settings.register_profile("thorough", max_examples=5000)

# What the fixtures below hand a test, for its parameters' annotations.


class PatchAll(Protocol):
    def __call__(self, name: str, value: object, /) -> None: ...


class RunMain(Protocol):
    def __call__(self, *argv: str) -> int: ...


class MakeTone(Protocol):
    def __call__(
        self,
        out: Path,
        expr_gate: str,
        dur: float,
        *,
        rate: int = ...,
        codec: str = ...,
        extra: list[str] | None = ...,
        freq: int = ...,
    ) -> Path: ...


class MakeCover(Protocol):
    def __call__(self, out: Path, size: int = ...) -> Path: ...


class FakeMedia(Protocol):
    def __call__(
        self,
        path: Path,
        *,
        duration: float = ...,
        codec: str = ...,
        rate: int = ...,
        channels: int = ...,
        bit_rate: int = ...,
        tags: dict[str, str] | None = ...,
        chapters: list[tuple[float, float, str]] | None = ...,
        cover: int | None = ...,
        chapter_track: bool = ...,
    ) -> Path: ...


type FFprobe = Callable[[Path], dict[str, Any]]


class StartAbs(Protocol):
    def __call__(self, root: Path | None = None) -> FakeAbs: ...


# Every module of the package (not __main__, which would run the program).
MODULES = [
    importlib.import_module(info.name)
    for info in pkgutil.walk_packages(audiobook_to_m4b.__path__, "audiobook_to_m4b.")
    if not info.name.endswith("__main__")
]


# ---- each test starts from the program's state as a new process has it -------

# Module-level state a run sets up for itself: main()'s settings and the caches
# a run fills. Each run is a process of its own, but the tests share one, so
# after each test these go back to how they were and no test sees another's.
RESET_EACH_TEST = {
    "output.quiet",  # --quiet
    "output.debug",  # --debug
    "audible_files.activation_bytes",  # --activation-bytes
    "util.COLLECTIONS",  # --collection-folder (cli.COLLECTIONS is the same set)
    "cli.COLLECTIONS",
    "filecache._loaded",  # what each file's audio held, from this run's state folder
    "filecache._fresh",
    "audible._lookup_cache",  # Audible lookups, from this run's state folder
    "audible._lookup_new",
    "net._down",  # hosts that failed every try during this run
}
# Facts about this machine, the same for every test: kept.
KEPT = {"parts._DELAYS"}  # each AAC encoder's start-up delay, measured once


def module_state() -> tuple[dict[str, tuple[object, object]], set[str]]:
    """Every module-level value of the program that isn't code: name -> (the
    object, a copy of what a dict, list or set holds); and the names of lazy
    imports not loaded yet, which change to what they name on first use."""
    state: dict[str, tuple[object, object]] = {}
    lazy: set[str] = set()
    for mod in MODULES:
        short = mod.__name__.removeprefix("audiobook_to_m4b.")
        for name, value in vars(mod).items():
            if isinstance(value, types.LazyImportType):
                lazy.add(f"{short}.{name}")
                continue
            if name.startswith("__") or callable(value) or isinstance(value, types.ModuleType):
                continue
            held: object = (
                cast("dict[Any, Any] | list[Any] | set[Any]", value).copy()
                if isinstance(value, dict | list | set)
                else None
            )
            state[f"{short}.{name}"] = (value, held)
    return state, lazy


def put_back(obj: object, held: object) -> None:
    """Give a dict, list or set back what it held, in place: other modules
    may hold the same one (cli.COLLECTIONS is util.COLLECTIONS)."""
    if isinstance(obj, dict | set | list) and type(held) is type(obj):
        box = cast("dict[Any, Any] | set[Any] | list[Any]", obj)
        box.clear()
        if isinstance(box, list):
            box.extend(cast("list[Any]", held))
        else:
            box.update(cast("Any", held))


@pytest.fixture(autouse=True)
def leaves_the_program_as_it_found_it() -> Iterator[None]:
    """Fail a test that leaves the program's state changed, the way a parallel
    build once left the cores divided for every build after it (the program
    restores it now); reset what a run sets up for itself (RESET_EACH_TEST).
    Defined before the other autouse fixtures, so it checks after their
    monkeypatching is undone."""
    import sys

    from audiobook_to_m4b.routing import ROUTE

    before, lazy = module_state()
    streams = (sys.stdout, sys.stderr)
    environ = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    cwd = Path.cwd()
    yield
    after, _ = module_state()
    changed: list[str] = []
    for key in before.keys() | after.keys():
        if key in KEPT or key in lazy:
            continue
        was, now = before.get(key), after.get(key)
        if was is not None and now is not None and was[0] is now[0] and was[1] == now[1]:
            continue
        mod_name, _, name = key.rpartition(".")
        mod = next(m for m in MODULES if m.__name__.removeprefix("audiobook_to_m4b.") == mod_name)
        if was is None:
            delattr(mod, name)
        else:
            obj, held = was
            put_back(obj, held)
            setattr(mod, name, obj)
        if key not in RESET_EACH_TEST:
            changed.append(key)
    if getattr(ROUTE, "log", None) is not None:
        ROUTE.log = None
        changed.append("routing.ROUTE.log (output still going to a build's log)")
    if (sys.stdout, sys.stderr) != streams:
        sys.stdout, sys.stderr = streams
        changed.append("sys.stdout/sys.stderr")
    now = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    if now != environ:
        keys = sorted(k for k in environ.keys() | now.keys() if environ.get(k) != now.get(k))
        changed.append(f"os.environ: {', '.join(keys)} (use monkeypatch.setenv)")
        for k in keys:
            if k in environ:
                os.environ[k] = environ[k]
            else:
                del os.environ[k]
    if Path.cwd() != cwd:
        os.chdir(cwd)
        changed.append("the working directory (use monkeypatch.chdir)")
    if changed:
        pytest.fail("the test left the program's state changed: " + ", ".join(sorted(changed)))


@pytest.fixture
def patch_all(monkeypatch: pytest.MonkeyPatch) -> PatchAll:
    """Replace a function or value in every module that refers to it by name.

    A module that does `from .audible import audible_get` holds its own
    reference, so patching only the defining module would miss its callers.
    """

    def patch(name: str, value: object, /) -> None:
        hits = [mod for mod in MODULES if name in vars(mod)]
        assert hits, f"no module of the package has {name!r}"
        for mod in hits:
            monkeypatch.setattr(mod, name, value)

    return patch


def mp4_tags(path: Path) -> MP4Tags:
    """The MP4 tags of a file the program wrote (it always writes some)."""
    tags = MP4(str(path)).tags
    assert tags is not None
    return tags


# A config file that doesn't exist, so tests never read the user's own.
NO_CONFIG = str(Path(__file__).parent / "no-such-config.toml")


def make_options(*argv: str, **fields: Any) -> Options:
    """Options as the command line makes them from argv (in the current
    folder, without a config file), then with fields changed:
    make_options("--audio", "aac", cores=2)."""
    return replace(parse_args([".", "--config", NO_CONFIG, *argv]), **fields)


MEDIA_TOOLS = {"ffmpeg", "ffprobe", "whisper", "mlx_whisper"}


@pytest.fixture(autouse=True)
def media_tools_only_when_marked(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test runs ffmpeg, ffprobe or whisper only if marked ffmpeg, so that
    `pytest -m "not ffmpeg"` is the suite that needs none of them. The others
    see ffmpeg and ffprobe on PATH (as CI's lint job, which has neither,
    wouldn't), since main() checks for them first; nothing gets to run them."""
    if request.node.get_closest_marker("ffmpeg"):
        return
    which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **kw: (
            f"/usr/bin/{name}" if name in ("ffmpeg", "ffprobe") else which(name, *a, **kw)
        ),
    )

    class Guarded(subprocess.Popen[Any]):
        def __init__(self, args: Any, *a: Any, **kw: Any) -> None:
            cmd = args if isinstance(args, str) else str(next(iter(args), ""))
            if Path(cmd.split()[0] if cmd else "").name in MEDIA_TOOLS:
                pytest.fail(f"runs {cmd.split()[0]}; mark the test @pytest.mark.ffmpeg")
            super().__init__(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", Guarded)


@pytest.fixture(autouse=True)
def own_state_dir(tmp_path: Path, patch_all: PatchAll) -> None:
    """Failure records, build logs and caches go to the test's folder, not
    ~/.local/state, where they'd mix with the user's own."""
    patch_all("STATE_DIR", tmp_path / "state")


class MadeMedia:
    """Where ffmpeg() keeps what it makes: a folder in pytest's cache, which
    the xdist workers share. None with `-p no:cacheprovider`."""

    folder: Path | None = None


def pytest_configure(config: pytest.Config) -> None:
    cache: pytest.Cache | None = getattr(config, "cache", None)
    if cache is not None:
        MadeMedia.folder = cache.mkdir("test-media")


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, exitstatus: int, config: pytest.Config
) -> None:
    """The tests run in a random order (pytest-randomly), and -q hides which:
    after a failure, say how to run them in the same order again."""
    seed = getattr(config.option, "randomly_seed", None)
    if exitstatus != pytest.ExitCode.OK and isinstance(seed, int):
        terminalreporter.write_line(
            f"Tests ran in random order; `--randomly-seed={seed}` repeats it, "
            "`-p no:randomly` runs them in file order."
        )


@functools.cache
def ffmpeg_version() -> str:
    return subprocess.run(["ffmpeg", "-version"], check=True, capture_output=True, text=True).stdout


def ffmpeg(*args: str | Path) -> None:
    """Make a test file with ffmpeg; the last argument is the file.

    What it makes is kept in pytest's cache (.pytest_cache/d/test-media),
    under a hash of ffmpeg's version, the arguments, and each input file's
    bytes (not its path, which differs between runs), so later runs copy it
    instead. `pytest --cache-clear` makes everything afresh.
    """
    argv = [str(a) for a in args]
    out = Path(argv[-1])
    if MadeMedia.folder is None:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *argv], check=True)
        return
    key = hashlib.sha256(ffmpeg_version().encode())
    for before, arg in zip(["", *argv], argv[:-1]):
        if before == "-i" and Path(arg).is_file():
            with Path(arg).open("rb") as f:
                key.update(b"file:" + hashlib.file_digest(f, "sha256").digest())
        else:
            key.update(arg.encode() + b"\0")
    kept = MadeMedia.folder / (key.hexdigest() + out.suffix)
    if not kept.exists():
        part = kept.with_name(f"{kept.name}.{os.getpid()}{out.suffix}")
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-y", *argv[:-1], str(part)], check=True)
            part.replace(kept)  # whole or not at all, if two workers make it at once
        finally:
            part.unlink(missing_ok=True)
    shutil.copyfile(kept, out)


def tone(
    out: Path,
    expr_gate: str,
    dur: float,
    *,
    rate: int = 22050,
    codec: str = "mp3",
    extra: list[str] | None = None,
    freq: int = 440,
) -> Path:
    """A sine tone, on where expr_gate (in t) is 1 and digitally silent elsewhere."""
    src = f"aevalsrc='0.3*sin(2*PI*{freq}*t)*({expr_gate})':s={rate}:d={dur}"
    codec_args = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", "64k"],
        "aac": ["-c:a", "aac", "-b:a", "64k"],
        "flac": ["-c:a", "flac"],
    }[codec]
    ffmpeg("-f", "lavfi", "-i", src, "-ac", "1", *codec_args, *(extra or []), str(out))
    return out


def cover(out: Path, size: int = 300) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"color=c=steelblue:s={size}x{size}", "-frames:v", "1", str(out))
    return out


@pytest.fixture
def make_tone() -> MakeTone:
    return tone


@pytest.fixture
def make_cover() -> MakeCover:
    return cover


@pytest.fixture
def run_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunMain:
    """Call main() with argv, without reading the user's config file."""

    def go(*argv: str) -> int:
        return main([*argv, "--config", str(tmp_path / "none.toml")])

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    return go


@pytest.fixture
def fake_media(patch_all: PatchAll) -> FakeMedia:
    """Files described rather than made: ffprobe's answers come from the
    description (an empty file stands on disk), so tests of what's built on
    top of it need no FFmpeg. Returns add(path, ...) -> path."""
    described: dict[Path, dict[str, Any]] = {}

    def add(
        path: Path,
        *,
        duration: float = 60.0,
        codec: str = "mp3",
        rate: int = 44100,
        channels: int = 2,
        bit_rate: int = 64000,
        tags: dict[str, str] | None = None,
        chapters: list[tuple[float, float, str]] | None = None,
        cover: int | None = None,
        chapter_track: bool = False,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        streams: list[dict[str, Any]] = [
            {
                "index": 0,
                "codec_type": "audio",
                "codec_name": codec,
                "sample_rate": str(rate),
                "channels": channels,
                "bit_rate": str(bit_rate),
                "duration": str(duration),
                "time_base": f"1/{rate}",
            }
        ]
        if cover:
            streams.append(
                {
                    "index": 1,
                    "codec_type": "video",
                    "codec_name": "mjpeg",
                    "width": cover,
                    "height": cover,
                    "disposition": {"attached_pic": 1},
                }
            )
        if chapter_track:  # the QuickTime chapter track Apple's players read
            streams.append({"index": len(streams), "codec_type": "data", "codec_name": "bin_data"})
        described[path.resolve()] = {
            "format": {"duration": str(duration), "bit_rate": str(bit_rate), "tags": tags or {}},
            "streams": streams,
            "chapters": [
                {"start_time": str(a), "end_time": str(b), "tags": {"title": t}}
                for a, b, t in chapters or []
            ],
        }
        return path

    def probe_file(path: Path, *, errors_only: bool = False) -> Probe:
        info = described.get(Path(path).resolve())
        if info is None:
            return Probe({}, ok=False, stderr=f"{path}: Invalid data found when processing input")
        return Probe(info)

    def packet_ticks(path: Path) -> int | None:
        info = described.get(Path(path).resolve())
        if info is None:
            return None
        audio = info["streams"][0]
        return round(float(audio["duration"]) * int(audio["sample_rate"]))

    patch_all("probe_file", probe_file)
    patch_all("packet_ticks", packet_ticks)
    return add


def probe(path: Path) -> dict[str, Any]:
    import json

    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


@pytest.fixture
def ffprobe() -> FFprobe:
    return probe


# ---- a fake Audiobookshelf ----------------------------------------------------

AUDIO_SUFFIXES = {".mp3", ".m4b", ".m4a", ".flac", ".ogg", ".opus"}


class FakeAbs:
    """An Audiobookshelf server over real HTTP on a free port, with one library.

    Like the real one: a scan makes an item of each folder holding audio (a
    file at the top is an item by itself), marks items whose files are gone
    isMissing, reads a new item's chapters and details (_metadata) from its
    file but keeps the ones it stored for an item it already knows; DELETE
    drops only the record. It doesn't honor .ignore, as the real file watcher
    doesn't for _replaced/.
    """

    TOKEN: str = "secret"

    def __init__(self, root: Path) -> None:
        import http.server
        import threading

        self.root: Path = root
        self.library: dict[str, Any] = {
            "id": "lib1",
            "name": "Audiobooks",
            "folders": [{"fullPath": str(root.resolve())}],
        }
        self.items: dict[str, dict[str, Any]] = {}
        self.progress: dict[str, dict[str, Any]] = {}
        self.bookmarks: list[dict[str, Any]] = []
        self.log: list[tuple[str, str, dict[str, Any] | None]] = []
        self.fail_next: list[int] = []  # statuses to answer with before serving again
        self.search_finds: bool = True  # False: the search misses, as fuzzy search can
        self._ids: int = 0
        fake = self

        @final
        class Handler(http.server.BaseHTTPRequestHandler):
            @override
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _serve(self) -> None:
                import json
                import urllib.parse

                url = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(url.query))
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                body: dict[str, Any] | None = json.loads(raw) if raw else None
                fake.log.append((self.command, url.path, body))
                if self.headers.get("Authorization") != f"Bearer {FakeAbs.TOKEN}":
                    status, out = 401, dict[str, Any](error="Unauthorized")
                elif fake.fail_next:
                    status, out = fake.fail_next.pop(0), {"error": "busy"}
                else:
                    status, out = fake.route(self.command, url.path, query, body)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = _serve

        self.httpd: http.server.ThreadingHTTPServer
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url: str = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def args(self) -> list[str]:
        """Command-line options pointing the program at this server."""
        return ["--abs-scan", "--abs-url", self.url, "--abs-token", self.TOKEN]

    def calls(self, method: str, prefix: str = "") -> list[tuple[str, dict[str, Any] | None]]:
        return [(p, b) for m, p, b in self.log if m == method and p.startswith(prefix)]

    # -- library state

    def scan(self) -> None:
        found: dict[str, tuple[bool, list[Path]]] = {}
        for d in [self.root, *sorted(p for p in self.root.rglob("*") if p.is_dir())]:
            audio = sorted(
                f
                for f in d.iterdir()
                if f.is_file() and f.suffix.lower() in AUDIO_SUFFIXES and not f.name.startswith(".")
            )
            if d == self.root:
                for f in audio:
                    found[f.name] = (True, [f])
            elif audio:
                found[d.relative_to(self.root).as_posix()] = (False, audio)
        by_rel = {it["relPath"]: it for it in self.items.values()}
        for rel, (is_file, files) in found.items():
            media = [{"metadata": {"filename": f.name, "size": f.stat().st_size}} for f in files]
            if (it := by_rel.get(rel)) is not None:
                it["media"]["audioFiles"] = media
                it["isMissing"] = False
                continue
            self._ids += 1
            iid = f"li_{self._ids}"
            self.items[iid] = {
                "id": iid,
                "relPath": rel,
                "isFile": is_file,
                "isMissing": False,
                "title": Path(rel).stem if is_file else Path(rel).name,
                "media": {
                    "audioFiles": media,
                    "chapters": self._chapters(files),
                    "metadata": self._metadata(files),
                    "tags": [],
                },
            }
        for rel, it in by_rel.items():
            if rel not in found:
                it["isMissing"] = True

    @staticmethod
    def _chapters(files: list[Path]) -> list[dict[str, Any]]:
        if len(files) != 1:
            return []
        chapters: list[dict[str, Any]] = probe(files[0]).get("chapters") or []
        return [
            {
                "id": i,
                "start": float(c["start_time"]),
                "end": float(c["end_time"]),
                "title": json_obj(c, "tags").get("title") or "",
            }
            for i, c in enumerate(chapters)
        ]

    @staticmethod
    def _metadata(files: list[Path]) -> dict[str, Any]:
        """A new book's details as the real server reads them from tags: a
        title, the composer as narrator and a description; no publisher,
        series or ASIN from an .m4b."""
        tags: dict[str, str] = {}
        if len(files) == 1:
            tags = {
                k.lower(): v for k, v in json_obj(probe(files[0]), "format").get("tags", {}).items()
            }
        return {
            "title": tags.get("title") or files[0].parent.name,
            "authors": [{"id": "au1", "name": tags["artist"]}] if tags.get("artist") else [],
            "narrators": [tags["composer"]] if tags.get("composer") else [],
            "series": [],
            "description": tags.get("description") or None,
            "publisher": None,
            "asin": None,
        }

    def item_at(self, rel: str) -> dict[str, Any]:
        return next(it for it in self.items.values() if it["relPath"] == rel)

    def route(
        self, method: str, path: str, query: dict[str, str], body: dict[str, Any] | None
    ) -> tuple[int, dict[str, Any]]:
        parts = path.strip("/").split("/")
        lib = self.library["id"]
        match method, parts:
            case "GET", ["api", "libraries"]:
                return 200, {"libraries": [self.library]}
            case "POST", ["api", "libraries", l, "scan"] if l == lib:
                self.scan()
                return 200, {}
            case "GET", ["api", "libraries", l, "items"] if l == lib:
                return 200, {"results": [dict(it, media={}) for it in self.items.values()]}
            case "GET", ["api", "libraries", l, "search"] if l == lib:
                q = query.get("q", "").casefold()
                hits = [
                    {"libraryItem": {"id": it["id"]}}
                    for it in self.items.values()
                    if self.search_finds and q and (q in it["title"].casefold())
                ]
                return 200, {"book": hits}
            case "GET", ["api", "items", iid] if iid in self.items:
                return 200, self.items[iid]
            case "DELETE", ["api", "items", iid] if iid in self.items:
                del self.items[iid]
                return 200, {}
            case "POST", ["api", "items", iid, "chapters"] if iid in self.items:
                self.items[iid]["media"]["chapters"] = (body or {})["chapters"]
                return 200, {"success": True}
            case "PATCH", ["api", "items", iid, "media"] if iid in self.items:
                media = self.items[iid]["media"]
                media["metadata"].update((body or {}).get("metadata") or {})
                if body and "tags" in body:
                    media["tags"] = body["tags"]
                return 200, {"updated": True}
            case "GET", ["api", "me"]:
                return 200, {"bookmarks": self.bookmarks}
            case "GET", ["api", "me", "progress", iid] if iid in self.progress:
                return 200, self.progress[iid]
            case "PATCH", ["api", "me", "progress", iid]:
                self.progress[iid] = {**self.progress.get(iid, {}), **(body or {})}
                return 200, {}
            case "POST", ["api", "me", "item", iid, "bookmark"]:
                self.bookmarks.append({"libraryItemId": iid, **(body or {})})
                return 200, {}
            case _:
                pass
        return 404, {"error": "Not Found"}


def no_sleep(_seconds: float) -> None:
    pass


@pytest.fixture
def fake_abs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StartAbs]:
    """Start a FakeAbs for tmp_path/"Audiobooks" (call it with another root),
    with sleeps between polls and retries skipped."""
    monkeypatch.setattr("time.sleep", no_sleep)
    servers: list[FakeAbs] = []

    def start(root: Path | None = None) -> FakeAbs:
        srv = FakeAbs(root or tmp_path / "Audiobooks")
        servers.append(srv)
        return srv

    yield start
    for srv in servers:
        srv.close()
