"""Many books: every folder below a directory that holds audio (--batch)."""

import os
from pathlib import Path
from typing import TYPE_CHECKING
lazy import time

from .build import build_book
from .constants import AUDIO_EXTS
from .discovery import find_audio
from .jobs import Job, newest_mtime, notify, print_failures, run_jobs, space_needed
from .output import error, say
from .plan import plan_book, print_plan
from .probe import audit_probe
from .util import BookError, natural_key, pmap

if TYPE_CHECKING:
    from .options import Options


def find_book_dirs(root: Path, skip: list[Path]) -> list[Path]:
    """Folders under root that directly contain audio files."""
    skip_r = [p.resolve() for p in skip]
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath).resolve()
        dirnames[:] = sorted(
            (x for x in dirnames if not x.startswith(".") and (here / x).resolve() not in skip_r),
            key=natural_key,
        )
        if any(Path(f).suffix.lower() in AUDIO_EXTS and not f.startswith(".") for f in filenames):
            found.append(Path(dirpath))
    return found


def up_to_date(d: Path) -> bool:
    """A .m4b in the folder newer than every other audio file there."""
    audio = [
        p
        for p in d.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    ]
    outputs = [p for p in audio if p.suffix.lower() == ".m4b"]
    sources = [p for p in audio if p.suffix.lower() != ".m4b"]
    if not outputs:
        return False
    newest_src = max((p.stat().st_mtime for p in sources), default=0)
    return max(p.stat().st_mtime for p in outputs) >= newest_src


def batch_one(d: Path, args: Options) -> Path | None:
    plan = plan_book(d, args)
    if (
        args.output_dir
        and not args.force
        and plan.output.exists()
        and plan.output.stat().st_mtime >= max(t.path.stat().st_mtime for t in plan.tracks)
    ):
        say(f"up to date: {plan.output}; skipping")
        return None
    print_plan(plan)
    return None if args.dry_run else build_book(plan, args)


def run_batch(root: Path, args: Options) -> tuple[list[Path], list[tuple[str, str]]]:
    skip = [Path(x).expanduser() for x in (args.archive_sources, args.output_dir) if x]
    books = find_book_dirs(root, skip)
    if not books:
        raise BookError(f"no folders with audio files under {root}")
    say(f"Found {len(books)} book folder(s) under {root}")
    started = time.monotonic()

    def name(d: Path) -> str:
        return str(d.relative_to(root)) if d != root else d.name

    todo: list[Path] = []
    for d in books:
        if not args.force and not args.output_dir and up_to_date(d):
            say(f"up to date: {name(d)}; skipping (use --force to rebuild)")
        else:
            todo.append(d)
    if args.dry_run:
        failed: list[tuple[str, str]] = []
        for n, d in enumerate(todo, 1):
            say(f"\n=== [{n}/{len(todo)}] {name(d)}")
            try:
                batch_one(d, args)
            except BookError as e:
                error(e)
                failed.append((name(d), str(e)))
        return [], failed

    # Each book's length and format, for the ETA and the disk space check.
    files = {d: find_audio(d, None) for d in todo}
    every = [f for fs in files.values() for f in fs]
    info = dict(zip(every, pmap(audit_probe, every)))
    jobs: list[Job] = []
    for d in todo:
        fs = files[d]
        secs = sum(info[f]["duration"] for f in fs)
        i0 = info[fs[0]] if fs else {}
        where = Path(args.output_dir).expanduser() if args.output_dir else d
        jobs.append(
            Job(
                name(d),
                str(d),
                secs,
                space_needed(secs, i0.get("rate", 0), i0.get("channels", 0), args),
                where,
                newest_mtime(fs),
                lambda d=d: batch_one(d, args),
            )
        )
    written, failed = run_jobs(
        jobs, args, Path(args.output_dir).expanduser() if args.output_dir else root
    )
    say(
        f"\nBatch: {len(written)} written, {len(failed)} failed, "
        f"{len(books) - len(written) - len(failed)} skipped",
        always=bool(written or failed),
    )
    print_failures(failed)
    notify(args, "batch", written, failed, started)
    return written, failed
