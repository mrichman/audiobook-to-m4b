"""Running an audit and the changes asked for on a library."""

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING
lazy import time

lazy import truststore

from ..audiobookshelf import abs_connect, abs_forget_archived, abs_step, abs_sync_files
from ..jobs import Job, newest_mtime, notify, print_failures, run_jobs, space_needed
from ..library.audit import (
    PROBLEMS,
    LibBook,
    audit_json,
    audit_library,
    classify,
    library_folders,
    print_audit,
)
from ..library.deep import deep_scan
from ..library.duplicates import abs_carry_over_dedupe, find_duplicates, run_dedupe
from ..library.fill import abs_after_fill, run_fill
from ..library.fix import fix_book
from ..library.housekeeping import clean_library, housekeeping
from ..library.organize import abs_capture, abs_carry_over, do_moves, plan_moves
from ..library.retitle import retitle_abs, run_retitle
from ..library.splits import (
    abs_capture_split,
    abs_carry_over_split,
    find_file_parts,
    find_splits,
    merge_split,
)
from ..output import ExitCode, error, note, result, say, warn
from ..probe import audit_probe
from ..util import BookError, pmap

if TYPE_CHECKING:
    from ..library.duplicates import Dedupe
    from ..library.fill import Fill
    from ..library.organize import Move
    from ..library.splits import Split
    from ..options import Options


def run_library(root: Path, args: Options) -> int:
    books = library = audit_library(root)
    if args.only:
        want = args.only.casefold()
        books = [b for b in books if want in b.folder.relative_to(root).as_posix().casefold()]
    if args.deep:
        deep_scan(books)  # after --only: decoding is slow
    splits = find_splits(books, root, force=args.force)
    find_file_parts(books, force=args.force)
    dupes = find_duplicates(books, root)
    hk = housekeeping(root, args.only)
    if args.json:
        json.dump(audit_json(books, root, splits, dupes, hk), sys.stdout, indent=1)
        result()
    else:
        print_audit(books, root, splits, dupes, hk)
    if not (args.organize or args.fix or args.clean or args.dedupe or args.fill):
        return ExitCode.OK
    srv = None
    if args.abs_scan and not args.dry_run:
        truststore.inject_into_ssl()
        srv = abs_connect(args, [root])

    moves: list[Move] = []
    if args.organize:
        moves, skipped = plan_moves(books, root)
        say(f"\nOrganize: {len(moves)} book(s) to move")
        for mv in moves:
            say(f"  {mv.base.relative_to(root) / mv.files[0].name} -> {mv.dest.relative_to(root)}/")
        for msg in skipped:
            say(f"  skipped: {msg}")
        if not args.dry_run and moves:
            if srv:
                abs_capture(srv, moves)
            do_moves(moves)
            moved = {m.dest for m in moves}
            fresh, _ = library_folders(root)
            again = [
                LibBook(d, fresh[d], len(d.relative_to(root).parts)) for d in moved if d in fresh
            ]
            infos = dict(
                zip(
                    [f for b in again for f in b.files],
                    pmap(audit_probe, [f for b in again for f in b.files]),
                )
            )
            for b in again:
                classify(b, infos, None)
            books = [b for b in books if not b.needs_organizing] + again

    cleaned: list[Path] = []
    if args.clean:
        cleaned = clean_library(hk, books, root, args)
        for b in books:
            if b.folder in cleaned:  # its leftovers are gone; not "mixed" any more
                b.files = [f for f in b.files if f not in b.leftovers]
                b.problems = [(c, m) for c, m in b.problems if c != "mixed"]

    deduped: list[Dedupe] = []
    if args.dedupe:
        deduped = run_dedupe(dupes, books, root, args, srv)
        gone = {c.book.folder for d in deduped for c in d.drop}
        books = [b for b in books if b.folder not in gone or b.folder.is_dir()]

    written: list[Path] = []
    failed: list[str] = []
    merges: list[Split] = []
    todo: list[LibBook] = []
    if args.fix == "all":
        # Moved books were re-read without their siblings; their parts are known.
        merges = [
            sp for sp in splits if not sp.blocker and all(b.folder.is_dir() for _, b in sp.parts)
        ]
        if args.limit:
            merges = merges[: args.limit]
        say(f"\nMerge: {len(merges)} split book(s) to join")
    building = args.fix in ("playback", "all")
    retitled: list[Path] = []
    if args.fix == "tags":
        retitled, tag_failed = run_retitle(books, root, args.dry_run)
        failed += tag_failed
    elif args.fix:
        todo = [b for b in books if b.fixable(args.fix)]
        if args.limit:
            todo = todo[: args.limit]
        say(f"Fix: {len(todo)} book(s) to convert")

    if building and args.dry_run:
        for n, sp in enumerate(merges, 1):
            say(
                f"\n=== merge [{n}/{len(merges)}] {sp.dest.relative_to(root)}  <-  "
                + ", ".join(b.folder.name for _, b in sp.parts)
            )
            try:
                merge_split(sp, root, args)
            except BookError as e:
                error(e)
        for n, b in enumerate(todo, 1):
            say(f"\n=== fix [{n}/{len(todo)}] {b.folder.relative_to(root)}")
            say(
                "  "
                + "; ".join(
                    PROBLEMS[c].split(":")[0] + (f" ({m})" if m else "")
                    for c, m in b.problems
                    if c in ("mp3-in-mp4", "codec", "audible", "separate", "parts")
                )
            )
            say(
                f"  -> about {b.built_bytes / 1e9:.1f} GB"
                + (", the audio copied as it is" if b.copied else " as ALAC")
            )
    elif building:
        started = time.monotonic()

        def merge_job(sp: Split) -> Path | None:
            if srv:
                try:
                    abs_capture_split(srv, sp)
                except OSError as e:
                    warn(f"Audiobookshelf request failed ({e}); progress won't be carried over")
            return merge_split(sp, root, args)

        jobs: list[Job] = []
        for sp in merges:
            parts = [b for _, b in sp.parts]
            secs = sum(b.seconds for b in parts)
            jobs.append(
                Job(
                    f"{sp.dest.relative_to(root)} (merging {len(parts)} parts)",
                    str(sp.dest),
                    secs,
                    space_needed(secs, parts[0].rate, parts[0].channels, args),
                    sp.dest,
                    newest_mtime([f for b in parts for f in b.files]),
                    lambda sp=sp: merge_job(sp),
                )
            )
        jobs.extend(
            Job(
                str(b.folder.relative_to(root)),
                str(b.folder),
                b.seconds,
                space_needed(b.seconds, b.rate, b.channels, args),
                b.folder,
                newest_mtime(b.files),
                lambda b=b: fix_book(b, root, args),
            )
            for b in todo
        )
        written, fails = run_jobs(jobs, args, root)
        failed = [f"{n}: {e.splitlines()[0]}" for n, e in fails]
        merges = [sp for sp in merges if sp.output]
        say(f"\nFix: {len(written)} written, {len(failed)} failed", always=bool(written or failed))
        print_failures(fails)
        notify(args, "library fix", written, fails, started)

    fills: list[Fill] = []
    if args.fill:
        # Books just converted or merged got their chapters and cover then.
        rebuilt = {b.folder for b in todo} | {b.folder for sp in merges for _, b in sp.parts}
        fills, fill_failed = run_fill(
            [b for b in books if b.folder not in rebuilt and all(f.exists() for f in b.files)],
            root,
            args,
            library,
        )
        failed += fill_failed
        written += [f.file for f in fills if f.file]

    if srv and (moves or written or cleaned or deduped or fills or retitled):
        # Each step on its own: one that fails (a request that still times out
        # after retries) doesn't stop the others.
        if abs_step("starting a scan", srv.post, f"/api/libraries/{srv.library['id']}/scan"):
            say(f"\nAudiobookshelf: scanning library {srv.library.get('name')!r}")
        if moves:
            abs_step("carrying progress over to moved books", abs_carry_over, srv, moves)
        for sp in merges:
            abs_step("carrying progress over to a merged book", abs_carry_over_split, srv, sp)
        for d in deduped:
            abs_step("carrying progress over to a kept copy", abs_carry_over_dedupe, srv, d)
        if fills:
            abs_step("updating filled covers and chapters", abs_after_fill, srv, fills)
        if retitled:
            abs_step("cleaning titles", retitle_abs, srv, retitled)
        filled = {f.file for f in fills}
        rebuilt = [w for w in written if w not in filled]
        if rebuilt and (args.abs_sync_chapters or args.abs_sync_details):
            abs_step(
                "matching chapters and details",
                lambda: abs_sync_files(
                    srv,
                    rebuilt,
                    chapters=args.abs_sync_chapters,
                    details=args.abs_sync_details,
                ),
            )
        abs_step("removing entries for archived files", abs_forget_archived, srv)
    elif (moves or written or deduped) and not args.dry_run and not args.abs_scan:
        note(
            "moved or converted books keep their listening progress only if Audiobookshelf "
            "is told about them: use --abs-scan (with abs_url/abs_token set)"
        )
    return ExitCode.FAILED if failed else ExitCode.OK
