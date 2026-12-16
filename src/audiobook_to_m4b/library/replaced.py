"""The library's _replaced/ folder: putting files back (--restore) and
emptying it of old ones (--purge-replaced).

Moves into _replaced/ are noted in its .moves.jsonl: where each file or
folder came from and when. Files archived before that note existed are put
back to the same path below the library (without the _duplicates/ or
_clean/ folder), and their age is the time they were moved there, as the
file system's change time gives it.
"""

import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import time

from ..archive import MOVES_LOG, library_archive, log_entry, move_into
from ..constants import LIBRARY_ARCHIVE
from ..jobs import FAILED_DIR
from ..library.duplicates import DUPES_DIR
from ..library.housekeeping import CLEAN_DIR
from ..output import ExitCode, result, say, warn
from ..util import BookError, fmt_bytes

if TYPE_CHECKING:
    from ..options import Options


@dataclass
class Archived:
    src: Path  # where it was in the library
    dst: Path  # where it is now, in _replaced/
    when: float  # when it was archived
    logged: bool  # from .moves.jsonl, not guessed from its path


def read_log(arc: Path) -> list[dict[str, Any]]:
    try:
        lines = (arc / MOVES_LOG).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue  # a line cut short by a crash
    return out


def live_moves(arc: Path) -> dict[str, dict[str, Any]]:
    """The log's moves not undone since, by their path in _replaced/."""
    moves: dict[str, dict[str, Any]] = {}
    for e in read_log(arc):
        if "restored" in e:
            moves.pop(e["restored"], None)
        elif "to" in e and "from" in e:
            moves[e["to"]] = e
    return moves


def archived(root: Path) -> list[Archived]:
    """Everything in the library's _replaced/ that can be put back."""
    arc = library_archive(root)
    if not arc.is_dir():
        return []
    out: list[Archived] = []
    for to, e in live_moves(arc).items():
        dst = arc / to
        if dst.exists():
            src = Path(e["from"])
            out.append(Archived(src if src.is_absolute() else root / src, dst, e["t"], True))
    covered = {a.dst for a in out}
    for f in sorted(arc.rglob("*")):
        rel = f.relative_to(arc)
        if (
            not f.is_file()
            or rel.parts[0] == FAILED_DIR
            or f.name in (".ignore", MOVES_LOG)
            or any(p in covered for p in (f, *f.parents))
        ):
            continue
        parts = rel.parts[1:] if rel.parts[0] in (DUPES_DIR, CLEAN_DIR) else rel.parts
        out.append(Archived(root.joinpath(*parts), f, f.stat().st_ctime, False))
    return out


def size_of(p: Path) -> int:
    try:
        if p.is_dir():
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        return p.stat().st_size
    except OSError:
        return 0


def prune_empty(d: Path, stop: Path) -> None:
    """Remove d and the folders above it, up to stop, while they're empty."""
    while d != stop and stop in d.parents:
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def run_restore(root: Path, target: str, args: Options) -> int:
    """Put back what came from target (a path in the library, or in _replaced/)."""
    arc = library_archive(root)
    t = Path(target).expanduser()
    if t.is_absolute():
        try:
            t = t.resolve().relative_to(root)
        except ValueError:
            raise BookError(f"{target} isn't in the library at {root}") from None
    in_archive = bool(t.parts) and t.parts[0] == LIBRARY_ARCHIVE
    base = root / t

    def picked(a: Archived) -> Archived | None:
        here = a.dst if in_archive else a.src
        if here == base or base in here.parents:  # the target, or something in it
            return a
        if here in base.parents and a.dst.is_dir():  # one file of an archived folder
            sub = base.relative_to(here)
            return Archived(a.src / sub, a.dst / sub, a.when, logged=False)
        return None

    # The latest copy of each path: a book fixed twice has two in _replaced/.
    latest: dict[Path, Archived] = {}
    for a in archived(root):
        if (p := picked(a)) and (p.src not in latest or p.when > latest[p.src].when):
            latest[p.src] = p
    if not latest:
        raise BookError(f"nothing in {LIBRARY_ARCHIVE}/ came from {t.as_posix()}")

    def rel(p: Path) -> str:
        return p.relative_to(root).as_posix()

    say(f"Restore: {len(latest)} item(s) from {LIBRARY_ARCHIVE}/")
    done = 0
    skipped: list[str] = []
    for a in sorted(latest.values(), key=lambda a: a.src):
        there = a.src.exists()
        if there and not args.force:
            skipped.append(
                f"{rel(a.src)} is there already (--force moves it to {LIBRARY_ARCHIVE}/ first)"
            )
            continue
        result(
            f"  {rel(a.dst)} -> {rel(a.src)}"
            + (f" (the one there now goes to {LIBRARY_ARCHIVE}/)" if there else "")
        )
        if args.dry_run:
            continue
        a.src.parent.mkdir(parents=True, exist_ok=True)
        # Out of _replaced/ first, so the file there now can take its place.
        back = a.src.with_name(f".restoring.{a.src.name}")
        shutil.move(str(a.dst), str(back))
        if there:
            move_into([a.src], arc / a.src.parent.relative_to(root), a.src.parent)
        back.rename(a.src)
        if a.logged:
            log_entry(arc, {"restored": a.dst.relative_to(arc).as_posix()})
        prune_empty(a.dst.parent, arc)
        done += 1
    for s in skipped:
        warn(f"not restored: {s}")
    if not args.dry_run:
        result(f"Restored {done} item(s)" + (f"; {len(skipped)} skipped" if skipped else ""))
        if done and not args.abs_scan:
            say("note: Audiobookshelf picks them up at its next scan (or use --abs-scan)")
    return ExitCode.FAILED if skipped else ExitCode.OK


def run_purge(root: Path, days: float, args: Options) -> int:
    """Delete what was archived more than days ago (asking unless --yes)."""
    arc = library_archive(root)
    cutoff = time.time() - days * 86400
    old = sorted((a for a in archived(root) if a.when < cutoff), key=lambda a: a.when)
    total = sum(size_of(a.dst) for a in old)
    say(
        f"Purge: {len(old)} item(s) in {LIBRARY_ARCHIVE}/ archived more than {days:g} day(s) "
        f"ago, {fmt_bytes(total)}"
    )
    for a in old[:20]:
        age = (time.time() - a.when) / 86400
        say(f"  {a.dst.relative_to(arc).as_posix()}  ({age:.0f} days)")
    if len(old) > 20:
        say(f"  ... and {len(old) - 20} more")
    if args.dry_run or not old:
        return ExitCode.OK
    if not args.yes:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            say("  skipped: not asked (no terminal); add --yes to delete them", always=True)
            return ExitCode.OK
        try:
            ans = input(f"  Delete these {len(old)} item(s) for good? [y/N] ")
        except EOFError:
            ans = ""
        if ans.strip().lower() not in ("y", "yes"):
            return ExitCode.OK
    failed: list[str] = []
    for a in old:
        try:
            if a.dst.is_dir():
                shutil.rmtree(a.dst)
            else:
                a.dst.unlink()
        except OSError as e:
            failed.append(f"{a.dst.relative_to(arc)}: {e}")
            continue
        prune_empty(a.dst.parent, arc)
    # Keep only the notes on what is still there.
    kept = [e for to, e in live_moves(arc).items() if (arc / to).exists()]
    tmp = arc / (MOVES_LOG + ".tmp")
    tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept), "utf-8")
    tmp.replace(arc / MOVES_LOG)
    for f in failed:
        warn(f"couldn't delete {f}")
    result(f"Purged {len(old) - len(failed)} item(s), {fmt_bytes(total)}")
    return ExitCode.FAILED if failed else ExitCode.OK
