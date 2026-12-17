"""State files that runs at the same time share (state.py): each run adds and
removes only its own entries, so none drops what another saved meanwhile."""

import json
import threading
import time
from pathlib import Path
from typing import Any

from conftest import PatchAll, make_options

from audiobook_to_m4b import audible, jobs
from audiobook_to_m4b.audible import cached_search, lookup_cache_file, save_lookup_cache
from audiobook_to_m4b.jobs import Job, failures_file, run_jobs
from audiobook_to_m4b.library.deep import deep_cache_file, load_results, save_results
from audiobook_to_m4b.state import read_json, update_json
from audiobook_to_m4b.util import BookError


def test_updates_at_once_all_land(tmp_path: Path):
    """Each update reads the file again under the lock: with a plain
    read-then-write, writers would overwrite each other's keys."""
    path = tmp_path / "shared.json"

    def writer(w: int) -> None:
        for i in range(25):
            update_json(path, lambda d, k=f"{w}-{i}", v=i: d.__setitem__(k, v))

    threads = [threading.Thread(target=writer, args=(w,)) for w in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(read_json(path)) == 200
    assert not path.with_suffix(".tmp").exists()


def test_a_damaged_file_reads_as_empty(tmp_path: Path):
    path = tmp_path / "x.json"
    assert read_json(path) == {}
    path.write_text("{not json", encoding="utf-8")
    assert read_json(path) == {}
    path.write_text("[1, 2]", encoding="utf-8")
    assert read_json(path) == {}
    update_json(path, lambda d: d.update(a=1))
    assert read_json(path) == {"a": 1}


def job(tmp_path: Path, key: str, work: Any) -> Job:
    return Job(name=key, key=key, seconds=0, need=0, where=tmp_path, mtime=1.0, work=work)


def test_failures_another_run_records_meanwhile_are_kept(tmp_path: Path):
    failures_file().parent.mkdir(parents=True, exist_ok=True)
    failures_file().write_text(json.dumps({"fixed": {"error": "x", "mtime": 0}}))

    def fail() -> None:
        # Another run, on another folder, records a failure while this one works.
        update_json(failures_file(), lambda d: d.update(theirs={"error": "y", "mtime": 0}))
        raise BookError("no audio")

    args = make_options("--retry-failed", min_free=0)
    written, failed = run_jobs(
        [job(tmp_path, "fixed", lambda: tmp_path / "a.m4b"), job(tmp_path, "mine", fail)], args
    )
    assert written == [tmp_path / "a.m4b"] and [n for n, _ in failed] == ["mine"]
    saved = read_json(failures_file())
    assert set(saved) == {"mine", "theirs"}  # "fixed" built, so forgotten
    assert saved["mine"]["error"] == "no audio" and saved["mine"]["mtime"] == 1.0


def test_lookups_another_run_cached_meanwhile_are_kept(patch_all: PatchAll):
    patch_all("_lookup_cache", None)
    patch_all("_lookup_new", set[str]())
    patch_all("audible_get", lambda *a: {"products": [{"asin": "B1", "language": "english"}]})
    cached_search("us", "Dune", "")  # loads the (empty) file, then looks up
    now = time.time()
    lookup_cache_file().parent.mkdir(parents=True, exist_ok=True)
    lookup_cache_file().write_text(
        json.dumps(
            {
                "us|emma|": {"t": now, "products": []},
                "us|dune|": {"t": now + 60, "products": [{"asin": "NEWER"}]},
            }
        )
    )
    save_lookup_cache()
    saved = read_json(lookup_cache_file())
    assert set(saved) == {"us|emma|", "us|dune|"}
    assert saved["us|dune|"]["products"] == [{"asin": "NEWER"}]  # the newer kept
    assert not audible._lookup_new
    lookup_cache_file().unlink()
    save_lookup_cache()  # nothing new since: nothing written
    assert not lookup_cache_file().exists()


def test_deep_results_another_run_saved_meanwhile_are_kept():
    deep_cache_file().parent.mkdir(parents=True, exist_ok=True)
    deep_cache_file().write_text(json.dumps({"/a.mp3": {"size": 1}}))
    results = load_results()
    deep_cache_file().write_text(json.dumps({"/a.mp3": {"size": 1}, "/b.mp3": {"size": 2}}))
    results["/c.mp3"] = {"size": 3}
    save_results({"/c.mp3": results["/c.mp3"]})
    assert set(load_results()) == {"/a.mp3", "/b.mp3", "/c.mp3"}


def test_jobs_module_has_no_whole_file_save():
    """The old save_failures wrote back everything a run had read."""
    assert not hasattr(jobs, "save_failures")
