"""Stopping parallel builds: Ctrl-C while --jobs > 1 builds run."""

import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

import pytest
from conftest import make_options

from audiobook_to_m4b import encode, jobs, routing
from audiobook_to_m4b.encode import ffmpeg_failure, run_ffmpeg
from audiobook_to_m4b.jobs import Job, failures_file, run_jobs
from audiobook_to_m4b.util import BookError

# Stands in for ffmpeg: starts writing the output, notes its process ID beside
# it, then runs until stopped (or 30 s, if nothing stops it).
ENCODER = (
    "import os, sys, time, pathlib; out = pathlib.Path(sys.argv[1]); "
    "out.write_bytes(b'half a book'); "
    "out.with_suffix('.pid').write_text(str(os.getpid())); time.sleep(30)"
)


def slow_build(partial: Path) -> Callable[[], Path]:
    """A build as build_book does it: the encoder writes partial, and a build
    that fails or is interrupted removes it."""

    def work() -> Path:
        try:
            rc, _, last = run_ffmpeg([sys.executable, "-c", ENCODER, str(partial)], echo=False)
            if rc != 0:
                raise BookError(ffmpeg_failure(rc, last))
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        return partial

    return work


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_ctrl_c_stops_every_build_and_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    partials = [tmp_path / f".Book {n}.partial.m4b" for n in (1, 2)]
    pids = [p.with_suffix(".pid") for p in partials]
    third_started: list[bool] = []

    def third() -> Path:
        third_started.append(True)
        return tmp_path / "Book 3.m4b"

    def ctrl_c_once_both_run(
        fs: list[Future[Path | None]], timeout: float | None = None, return_when: str = ""
    ) -> tuple[set[Future[Path | None]], set[Future[Path | None]]]:
        """The main thread waits here while builds run: Ctrl-C lands here."""
        deadline = time.monotonic() + 10
        while not (all(p.exists() for p in pids) and len(encode.LIVE) == 2):
            if time.monotonic() > deadline:
                pytest.fail("the two builds never got going")
            time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr(jobs, "wait", ctrl_c_once_both_run)
    work = [slow_build(partials[0]), slow_build(partials[1]), third]
    todo = [
        Job(name=f"Book {n}", key=str(tmp_path / f"Book {n}"), seconds=60, need=0,
            where=tmp_path, mtime=1.0, work=w)
        for n, w in enumerate(work, 1)
    ]  # fmt: skip

    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run_jobs(todo, make_options(jobs=2, min_free=0))

    assert time.monotonic() - started < 10  # stopped, not left to run their 30 s
    assert "interrupted: stopping the builds in progress" in capsys.readouterr().err
    for pid in pids:
        assert not alive(int(pid.read_text()))  # no stray encoder
    assert not encode.LIVE
    assert not any(p.exists() for p in partials)  # no half-written book
    assert not third_started  # the book still waiting never starts
    assert not failures_file().exists()  # being stopped isn't a failure to remember
    assert routing.builds_at_once == 1  # stopped or not, later builds get the cores back
