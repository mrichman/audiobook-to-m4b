"""Running without the GIL (free-threaded Python, 3.15t).

The program does its work on threads: books built side by side (--jobs),
files probed and parts encoded in parallel, catalogs looked up four at a
time. On a free-threaded build those threads really run at once, so what
they share (the caches, the failure record) must hold up without the GIL's
help. These tests start many threads together on that shared state; they
run on every build, and CI runs them on 3.15t too.
"""

import importlib
import json
import sys
import sysconfig
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MODULES, PatchAll, make_options

from audiobook_to_m4b import filecache, routing
from audiobook_to_m4b.audible import cached_search, lookup_cache_file, save_lookup_cache
from audiobook_to_m4b.jobs import Job, failures_file, run_jobs
from audiobook_to_m4b.state import read_json
from audiobook_to_m4b.util import BookError

THREADS = 16

free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def all_at_once(work: Callable[[int, threading.Barrier], None], threads: int = THREADS) -> None:
    """Run work(i, together) for i in 0 ... threads - 1, each on its own
    thread, released at once so they contend; work can line them up again
    with together.wait(). Re-raises the first error any of them hit."""
    together = threading.Barrier(threads)
    errors: list[BaseException] = []

    def run(i: int) -> None:
        together.wait()
        try:
            work(i, together)
        except BaseException as e:
            errors.append(e)

    pool = [threading.Thread(target=run, args=(i,)) for i in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    if errors:
        raise errors[0]


@pytest.mark.skipif(not free_threaded, reason="needs a free-threaded build (3.15t)")
def test_the_gil_stays_off():
    """Importing a C extension that doesn't declare itself safe without the
    GIL turns it back on for the whole process, without failing. Every module
    of the program, and the libraries it runs with, must leave it off."""
    assert MODULES  # conftest imported every module of the program
    for library in ("mutagen.mp4", "shtab", "truststore"):  # what it runs with
        importlib.import_module(library)
    importlib.import_module("truststore").inject_into_ssl()
    assert not sys._is_gil_enabled()


def test_the_file_cache_loses_nothing_to_threads_at_once(tmp_path: Path):
    """Each file's first entries are written by every thread at once. Without
    the cache's lock two threads can each start the entry and one's result is
    lost: on 3.15t this fails most runs then (7 in 10 when tried), and never
    with the GIL, which is why CI runs it free-threaded too."""
    files = [tmp_path / f"{n:04}.mp3" for n in range(1000 if free_threaded else 100)]
    for f in files:
        f.write_bytes(b"x" * (len(f.name) + int(f.stem)))

    def probe_all(i: int, together: threading.Barrier) -> None:
        for f in files:
            together.wait()  # every thread at this file's first entry at once
            # Each thread asks for its own measure of every file, and one
            # measure every thread shares.
            assert filecache.remembered(f, f"mine {i}", lambda f=f, i=i: [f.name, i]) == [f.name, i]
            assert (
                filecache.remembered(f, "shared", lambda f=f: f.stat().st_size) == f.stat().st_size
            )

    all_at_once(probe_all)
    filecache.save()
    saved = read_json(filecache.cache_file())
    assert len(saved) == len(files)
    for f in files:
        entry = saved[str(f.resolve())]
        assert {f"mine {i}" for i in range(THREADS)} <= set(entry)
        assert entry["shared"] == f.stat().st_size


def test_catalog_lookups_at_once_are_all_kept(patch_all: PatchAll):
    patch_all("_lookup_cache", None)  # not loaded yet: the first threads race to load it
    patch_all("_lookup_new", set[str]())
    patch_all(
        "audible_get",
        lambda _region, _path, params: {
            "products": [{"asin": params["title"], "title": params["title"], "language": "english"}]
        },
    )
    titles = [f"Book number {n}" for n in range(40)]

    def look(i: int, _together: threading.Barrier) -> None:
        for t in titles[i % 4 :] + titles[: i % 4]:  # all of them, from different places
            assert cached_search("us", t, "")[0]["asin"] == t

    all_at_once(look)
    save_lookup_cache()
    saved = json.loads(lookup_cache_file().read_text(encoding="utf-8"))
    assert {f"us|book number {n}|" for n in range(40)} == set(saved)


def test_builds_side_by_side_keep_every_result_and_failure(tmp_path: Path):
    """--jobs 8 over many books, a third of them failing: each one written is
    listed, and each failure is in the record, which every build updates."""

    def build(n: int) -> Callable[[], Path]:
        def work() -> Path:
            if n % 3 == 0:
                raise BookError(f"book {n} is broken")
            return tmp_path / f"Book {n}.m4b"

        return work

    books = [
        Job(name=f"Book {n}", key=str(tmp_path / f"Book {n}"), seconds=60.0, need=0,
            where=tmp_path, mtime=1.0, work=build(n))
        for n in range(48)
    ]  # fmt: skip
    written, failed = run_jobs(books, make_options(jobs=8, min_free=0, retry_failed=True))
    assert sorted(written) == sorted(tmp_path / f"Book {n}.m4b" for n in range(48) if n % 3)
    assert sorted(name for name, _ in failed) == sorted(f"Book {n}" for n in range(0, 48, 3))
    record: dict[str, Any] = read_json(failures_file())
    assert set(record) == {str(tmp_path / f"Book {n}") for n in range(0, 48, 3)}
    assert routing.builds_at_once == 1  # what runs next has the cores to itself
