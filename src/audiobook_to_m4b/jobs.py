"""Running many builds: side by side, with an ETA, space checks and a record of failures."""

import contextlib
import json
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import platform
lazy import shlex
lazy import tempfile
lazy import time
lazy from collections import deque
lazy from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

lazy import truststore

from . import routing
from .archive import library_archive, prepare_archive
from .constants import STATE_DIR
from .encode import stop_encodes
from .fs import builds_locally
from .net import http_get
from .output import error, say, warn
from .routing import ROUTE
from .state import read_json, update_json
from .util import BookError, Traced, fmt_span, fmt_time, safe_name

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

    from .options import Options


@dataclass
class Job:
    name: str  # shown in the progress lines
    key: str  # the book's folder, for the failure record
    seconds: float  # length of its audio (0 if not known)
    need: int  # disk space the build needs, output and temp files
    where: Path  # where the output goes
    mtime: float  # newest source file, to notice when it's replaced
    work: Callable[[], Path | None]  # builds it; None: nothing to do after all


def space_needed(seconds: float, rate: int, channels: int, args: Options) -> int:
    """Rough bytes for the output plus the decoded temp files."""
    pcm = seconds * (rate or 44100) * (channels or 2) * 2
    if args.audio == "aac":
        m = re.match(r"(\d+)", args.bitrate or "")
        kbps = int(m.group(1)) if m else (128 if (args.channels or channels) != 1 else 64)
        out = seconds * kbps * 1000 / 8
    else:
        out = pcm * 0.55  # ALAC of decoded speech; copied audio is smaller
    temp = 0 if args.audio == "copy" else pcm * 0.75  # FLAC at level 0
    return int(out + temp)


def newest_mtime(files: list[Path]) -> float:
    return max((f.stat().st_mtime for f in files if f.exists()), default=0.0)


def failures_file() -> Path:
    return STATE_DIR.expanduser() / "failed.json"


def load_failures() -> dict[str, dict[str, Any]]:
    return read_json(failures_file())


def record_failure(key: str, entry: dict[str, Any] | None) -> None:
    """Remember a book's failure (None: forget it), leaving other books'
    entries as they are now, including ones another run added since."""

    def change(data: dict[str, Any]) -> None:
        if entry is None:
            data.pop(key, None)
        else:
            data[key] = entry

    update_json(failures_file(), change, indent=1, sort_keys=True)


def device_free(p: Path) -> tuple[int, int]:
    """(device, free bytes) of the file system p is on, or would be on."""
    while not p.exists():
        p = p.parent
    return p.stat().st_dev, shutil.disk_usage(p).free


FAILED_DIR = "_failed"  # in the library's _replaced/: failures and their logs


class LibraryFailures:
    """The failure record kept in the library itself (_replaced/_failed/),
    so a run from another computer can be looked into from anywhere: each
    failed book's error, when and where it ran, and a copy of its log."""

    def __init__(self, library: Path | None) -> None:
        self.dir: Path | None = library_archive(library) / FAILED_DIR if library else None
        self.library: Path | None = library
        self.data: dict[str, dict[str, Any]] = {}
        if self.dir:
            with contextlib.suppress(OSError, ValueError):
                self.data = json.loads((self.dir / "failed.json").read_text(encoding="utf-8"))

    def _key(self, j: Job) -> str:
        assert self.library is not None  # only called when self.dir is set
        try:
            return str(Path(j.key.removeprefix("fill:")).relative_to(self.library)) + (
                " (fill)" if j.key.startswith("fill:") else ""
            )
        except ValueError:
            return j.key

    def failed(self, j: Job, err: str, log: Path | None) -> None:
        if not self.dir:
            return
        try:
            prepare_archive(self.dir)
            entry = {
                "error": err[:4000],
                "when": time.strftime("%Y-%m-%d %H:%M"),
                "computer": platform.node(),
            }
            if log and log.exists():
                kept = self.dir / f"{time.strftime('%Y%m%d-%H%M%S')} {log.name}"
                shutil.copyfile(log, kept)
                entry["log"] = kept.name
            self.data[self._key(j)] = entry
            self._save()
        except OSError as e:
            warn(f"couldn't record the failure in {self.dir} ({e})")

    def done(self, j: Job) -> None:
        if self.dir and self.data.pop(self._key(j), None) is not None:
            with contextlib.suppress(OSError):
                self._save()

    def _save(self) -> None:
        assert self.dir is not None
        tmp = self.dir / "failed.json.tmp"
        tmp.write_text(
            json.dumps(self.data, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(self.dir / "failed.json")


def print_failures(failed: list[tuple[str, str]]) -> None:
    """The failures at the end of a run, each with ffmpeg's or the check's reason."""
    for n, e in failed:
        head, *more = e.splitlines()
        say(f"  failed: {n}: {head}", always=True)
        for line in more:
            say(f"    {line.strip()}", always=True)


def run_jobs(
    jobs: list[Job], args: Options, library: Path | None = None
) -> tuple[list[Path], list[tuple[str, str]]]:
    """Build each job, args.jobs at a time; returns (written, [(name, error)]).
    Failures are also recorded in library/_replaced/_failed/ with their logs."""
    before = routing.builds_at_once
    try:
        return _run_jobs(jobs, args, library)
    finally:
        routing.builds_at_once = before  # what runs next has the cores to itself again


def _run_jobs(
    jobs: list[Job], args: Options, library: Path | None
) -> tuple[list[Path], list[tuple[str, str]]]:
    failures = load_failures()
    lib_failures = LibraryFailures(None if args.dry_run else library)
    if not args.retry_failed:
        before = [
            j for j in jobs if j.key in failures and failures[j.key].get("mtime", 0) >= j.mtime
        ]
        if before:
            say(
                f"\nSkipping {len(before)} book(s) that failed before and haven't changed "
                "since (--retry-failed tries them again):"
            )
            for j in before[:10]:
                say(f"  {j.name}: {failures[j.key].get('error', '?').splitlines()[0]}")
            if len(before) > 10:
                say(f"  ... and {len(before) - 10} more; see {failures_file()}")
            jobs = [j for j in jobs if j not in before]
    n = max(1, min(args.jobs, len(jobs) or 1))
    routing.builds_at_once = n
    min_free = int(args.min_free * 1e9)
    temp_dir = Path(tempfile.gettempdir())
    logs = None
    if n > 1:
        logs = STATE_DIR.expanduser() / "logs" / time.strftime("%Y%m%d-%H%M%S")
        logs.mkdir(parents=True, exist_ok=True)
        say(f"\nBuilding {len(jobs)} book(s), {n} at a time; each book's output goes to {logs}/")

    lock = threading.Lock()
    reserved: dict[int, int] = {}  # device -> bytes promised to running builds
    written: list[Path] = []
    failed: list[tuple[str, str]] = []
    total = sum(j.seconds for j in jobs)
    done_s = 0.0
    counted = 0
    t0 = time.monotonic()
    stopping = threading.Event()

    def demands(j: Job) -> dict[int, tuple[int, int]]:
        """device -> (free, bytes this job needs there)."""
        out_dev, out_free = device_free(j.where)
        tmp_dev, tmp_free = device_free(temp_dir)
        temp_part = j.need // 2 if args.audio != "copy" else 0
        out_part = j.need - temp_part
        d = {out_dev: (out_free, out_part)}
        free, need = d.get(tmp_dev, (tmp_free, 0))
        # For a network share the book is built in the temp folder, then copied.
        local = out_part if builds_locally(j.where / "x") else 0
        d[tmp_dev] = (free, need + temp_part + local)
        return d

    def short_of(j: Job) -> str | None:
        for dev, (free, need) in demands(j).items():
            if free - reserved.get(dev, 0) - need < min_free:
                return (
                    f"not enough disk space: needs about {need / 1e9:.0f} GB and "
                    f"{args.min_free:g} GB must stay free, "
                    f"{(free - reserved.get(dev, 0)) / 1e9:.0f} GB available"
                )
        return None

    def reserve(j: Job, sign: int) -> None:
        with lock:
            for dev, (_, need) in demands(j).items():
                reserved[dev] = reserved.get(dev, 0) + sign * need

    def log_of(i: int, j: Job) -> Path | None:
        return logs / f"{i:04d} {safe_name(j.name)[:90]}.log" if logs else None

    def run_one(i: int, j: Job) -> Path | None:
        log = log_of(i, j)
        if log is None:
            return j.work()
        with log.open("w", encoding="utf-8", buffering=1) as fh:
            ROUTE.log = fh
            try:
                return j.work()
            except BookError as e:
                error(e)
                raise
            finally:
                ROUTE.log = None

    def report(
        i: int, j: Job, started: float, out: Path | None, err: str | None, lasting: bool = True
    ) -> None:
        """Print how a job went; lasting failures are remembered for later runs."""
        nonlocal done_s, counted
        counted += 1
        took = fmt_span(time.monotonic() - started)
        if err is None:
            done_s += j.seconds
            if out:
                written.append(out)
            if failures.pop(j.key, None) is not None:
                record_failure(j.key, None)
            lib_failures.done(j)
            what = f"done in {took}" if out else "nothing to do"
        else:
            failed.append((j.name, err))
            if lasting and not stopping.is_set():
                failures[j.key] = {
                    "error": err[:4000],
                    "mtime": j.mtime,
                    "when": time.strftime("%Y-%m-%d %H:%M"),
                }
                record_failure(j.key, failures[j.key])
                lib_failures.failed(j, err, log_of(i, j))
            what = (f"FAILED after {took}: " if lasting else "not started: ") + err.splitlines()[0]
        elapsed = time.monotonic() - t0
        if total and done_s:
            # Audio still to build, at the pace so far (in audio seconds per second).
            remaining = sum(x.seconds for x in pending_jobs) + sum(
                x.seconds for x, _ in running.values()
            )
            span = fmt_span(remaining * elapsed / done_s)
            eta = (
                f"; {done_s / total:.0%} of the audio done, "
                + ("" if span.startswith("under") else "about ")
                + f"{span} to go"
                if remaining
                else ""
            )
        else:
            eta = ""
        say(f"[{counted}/{len(jobs)}] {j.name}: {what}{eta}", always=True)
        if err:
            for line in err.splitlines()[1:]:
                say(f"  {line.strip()}", always=True)
            if logs:
                say(f"  log: {log_of(i, j)}", always=True)

    pending = deque(enumerate(jobs, 1))
    pending_jobs = [j for _, j in pending]
    running: dict[Future[Path | None], tuple[Job, tuple[int, float]]] = {}  # job, (index, started)
    if n == 1:
        while pending:
            i, j = pending.popleft()
            pending_jobs.remove(j)
            if msg := short_of(j):
                report(i, j, time.monotonic(), None, msg, lasting=False)
                continue
            say(f"\n=== [{i}/{len(jobs)}] {j.name}")
            started = time.monotonic()
            try:
                out = run_one(i, j)
            except BookError as e:
                error(e)
                report(i, j, started, None, str(e))
            else:
                report(i, j, started, out, None)
        return written, failed

    pool = ThreadPoolExecutor(n)
    last_beat = time.monotonic()
    try:
        while pending or running:
            while pending and len(running) < n:
                i, j = pending[0]
                if msg := short_of(j):
                    if running:
                        break  # wait for a running build to finish and free its space
                    pending.popleft()
                    pending_jobs.remove(j)
                    report(i, j, time.monotonic(), None, msg, lasting=False)
                    continue
                pending.popleft()
                pending_jobs.remove(j)
                reserve(j, +1)
                running[pool.submit(run_one, i, j)] = (j, (i, time.monotonic()))
                say(
                    f"started: {j.name}"
                    + (f" ({fmt_time(j.seconds)} of audio)" if j.seconds else "")
                )
            finished, _ = wait(list(running), timeout=60, return_when=FIRST_COMPLETED)
            for fut in finished:
                j, (i, started) = running.pop(fut)
                reserve(j, -1)
                try:
                    report(i, j, started, fut.result(), None)
                except BookError as e:
                    report(i, j, started, None, str(e))
                except Exception as e:
                    report(i, j, started, None, f"{type(e).__name__}: {e}")
            if not finished and time.monotonic() - last_beat >= 600:
                last_beat = time.monotonic()
                say(
                    "  still building: "
                    + ", ".join(
                        f"{j.name} ({fmt_span(time.monotonic() - st)})"
                        for j, (_, st) in running.values()
                    )
                )
    except KeyboardInterrupt:
        stopping.set()
        say("\ninterrupted: stopping the builds in progress ...", always=True)
        stop_encodes()  # each build then fails and removes its partial file
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return written, failed


def notify(
    args: Options, what: str, written: list[Path], failed: list[tuple[str, str]], started: float
) -> None:
    """Tell --notify how a run went: POST to a URL (ntfy-style), or run a command
    with the title and message as its last two arguments. --notify-on says
    when: change (a book written or failed), failure, or always."""
    target = args.notify
    if not target or args.dry_run:
        return
    on = args.notify_on
    if (on == "failure" and not failed) or (on != "always" and not (written or failed)):
        return
    title, message = run_summary(what, written, failed, started)
    try:
        if re.match(r"https?://", target):
            truststore.inject_into_ssl()
            http_get(
                target, data=message.encode(), method="POST", headers={"Title": title}, timeout=30
            )
        else:
            cmd = [*shlex.split(target), title, message]
            with Traced(cmd) as t:
                t.rc = subprocess.run(t.cmd, check=False, timeout=60).returncode
    except (OSError, subprocess.SubprocessError) as e:
        warn(f"--notify failed ({e})")


def run_summary(
    what: str, written: list[Path], failed: list[tuple[str, str]], started: float
) -> tuple[str, str]:
    title = f"audiobook-to-m4b: {what} " + (
        "finished" if not failed else f"finished, {len(failed)} failed"
    )
    lines = [f"{len(written)} book(s) written in {fmt_span(time.monotonic() - started)}."]
    lines += [f"failed: {n}: {e.splitlines()[0]}" for n, e in failed[:10]]
    return title, "\n".join(lines)
