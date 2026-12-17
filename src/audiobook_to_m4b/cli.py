"""The entry point: run a book, a batch, a library or interactive mode."""

import shutil
import signal
import sys
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING
lazy import unicodedata

lazy import truststore

from . import audible_files, output
from .audiobookshelf import abs_scan
from .batch import run_batch
from .build import build_book
from .chapter_list import run_chapter_edit
from .interactive import run_interactive
from .library.replaced import run_purge, run_restore
from .library.run import run_library
from .media import ffmpeg_version
from .options import parse_args
from .output import ExitCode, error, say, warn
from .plan import plan_book, print_plan
from .routing import Routed
from .runlock import Busy, run_lock
from .util import COLLECTIONS, BookError

if TYPE_CHECKING:
    from .options import Options


def _terminated(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt  # clean up as for Ctrl-C: no partial files, no stray ffmpeg


FFMPEG_FOR_MP3_COPY = (9, 1)


def ffmpeg_warning(args: Options) -> str | None:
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


def busy(e: Busy, args: Options) -> int:
    """Another run has the folders. A scheduled --quiet run says nothing and
    exits 0: the one still working will report what it does, and a NAS's task
    scheduler would report any other status as a failure."""
    if args.quiet:
        return ExitCode.OK
    error(e)
    return ExitCode.BUSY


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _terminated)
    args = parse_args(argv)
    if args.debug:
        output.debug = True
    audible_files.activation_bytes = args.activation_bytes
    output.quiet = args.quiet
    COLLECTIONS.clear()
    COLLECTIONS.update(
        unicodedata.normalize("NFC", c).strip().casefold() for c in args.collection_folders or []
    )
    root = Path(args.directory).expanduser().resolve()
    editing = bool(args.chapters_in or args.chapters_out)  # one .m4b, which may be named
    if not (root.is_dir() or (editing and root.is_file())):
        # A usage error, reported before what's missing from PATH.
        error(f"{root} is not a directory" + (" or a file" if editing else ""))
        return ExitCode.USAGE
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            error(f"{tool} not found on PATH")
            return ExitCode.FAILED
    if msg := ffmpeg_warning(args):
        warn(msg)
    if editing:
        try:
            with run_lock(root, args):
                status, written = run_chapter_edit(root, args)
        except Busy as e:
            return busy(e, args)
        if args.abs_scan and written:
            truststore.inject_into_ssl()
            abs_scan(args, written)
        return status
    if args.interactive:
        try:
            return run_interactive(root, list(sys.argv[1:] if argv is None else argv))
        except Busy as e:
            return busy(e, args)
        except BookError as e:
            error(e)
            return ExitCode.FAILED
        except KeyboardInterrupt:
            say("\ninterrupted", always=True)
            return ExitCode.INTERRUPTED
    written: list[Path] = []
    status = ExitCode.OK
    if args.jobs > 1 and not args.dry_run:
        sys.stdout, sys.stderr = Routed(sys.stdout), Routed(sys.stderr)
    try:
        with run_lock(root, args):
            if args.restore:
                return run_restore(root, args.restore, args)
            if args.purge_replaced is not None:
                return run_purge(root, args.purge_replaced, args)
            if args.audit:
                return run_library(root, args)
            if args.batch:
                written, failed = run_batch(root, args)
                status = ExitCode.FAILED if failed else ExitCode.OK
            else:
                plan = plan_book(root, args)
                print_plan(plan)
                if not args.dry_run:
                    written.append(build_book(plan, args))
    except Busy as e:
        return busy(e, args)
    except BookError as e:
        error(e)
        return ExitCode.FAILED
    except KeyboardInterrupt:
        say("\ninterrupted", always=True)
        return ExitCode.INTERRUPTED
    if args.abs_scan and written:
        truststore.inject_into_ssl()
        abs_scan(args, written)
    return status
