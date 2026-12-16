"""The entry point: run a book, a batch, a library or interactive mode."""

import functools
import re
import shutil
import signal
import sys
from pathlib import Path
lazy import unicodedata

lazy import truststore

from . import util
from .audiobookshelf import abs_scan
from .batch import run_batch
from .build import build_book
from .interactive import run_interactive
from .library.replaced import run_purge, run_restore
from .library.run import run_library
from .options import parse_args
from .plan import plan_book, print_plan
from .routing import Routed
from .util import COLLECTIONS, BookError, run, warn


def _terminated(signum, frame) -> None:
    raise KeyboardInterrupt  # clean up as for Ctrl-C: no partial files, no stray ffmpeg


FFMPEG_FOR_MP3_COPY = (9, 1)


@functools.cache
def ffmpeg_version() -> tuple[int, int] | None:
    """FFmpeg's release number; None for a development build ("N-12345-g...")."""
    first = (run(["ffmpeg", "-version"]).stdout or "").partition("\n")[0]
    m = re.match(r"ffmpeg version n?(\d+)\.(\d+)", first)
    return (int(m[1]), int(m[2])) if m else None


def ffmpeg_warning(args) -> str | None:
    """Older FFmpeg keeps MP3s in an .m4b (--audio copy) with uneven timestamps
    (9.0) or a wrong length (8.0, 7.1), and the checks then refuse the build."""
    if args.audio != "copy":
        return None
    v = ffmpeg_version()
    if v is None or v >= FFMPEG_FOR_MP3_COPY:
        return None
    return (
        f"FFmpeg {v[0]}.{v[1]} can't keep MP3s as they are: with MP3 sources, --audio copy "
        "builds fail their checks. Install FFmpeg 9.1 or newer, or drop --audio copy "
        "(MP3s are then encoded to lossless ALAC)"
    )


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _terminated)
    args = parse_args(argv)
    if args.debug:
        util.debug = True
    util.quiet = args.quiet
    COLLECTIONS.clear()
    COLLECTIONS.update(
        unicodedata.normalize("NFC", c).strip().casefold() for c in args.collection_folders or []
    )
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"error: {tool} not found on PATH", file=sys.stderr)
            return 1
    if msg := ffmpeg_warning(args):
        warn(msg)
    root = Path(args.directory).expanduser().resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 1
    if args.interactive:
        try:
            return run_interactive(root, list(sys.argv[1:] if argv is None else argv))
        except BookError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            return 130
    written: list[Path] = []
    status = 0
    if args.jobs > 1 and not args.dry_run:
        sys.stdout, sys.stderr = Routed(sys.stdout), Routed(sys.stderr)
    try:
        if args.restore:
            return run_restore(root, args.restore, args)
        if args.purge_replaced is not None:
            return run_purge(root, args.purge_replaced, args)
        if args.audit:
            return run_library(root, args)
        if args.batch:
            written, failed = run_batch(root, args)
            status = 1 if failed else 0
        else:
            plan = plan_book(root, args)
            print_plan(plan)
            if not args.dry_run:
                written.append(build_book(plan, args))
    except BookError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    if args.abs_scan and written:
        truststore.inject_into_ssl()
        abs_scan(args, written)
    return status
