"""Everything the program writes for people to read, and how it exits.

- result(): what was asked for (a plan, an audit, what a run did), on stdout.
- say() and note(): progress, on stderr; --quiet drops them.
- warn() and error(): on stderr, always.
- trace(): with --debug, each external command and how it ended, on stderr.

Builds running side by side (--jobs) swap sys.stdout and sys.stderr for
routing.Routed so that each build's lines land in its own log; these functions
look the streams up on every call, so they follow.
"""

import os
import sys
from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    """The program's exit status (documented in the README)."""

    OK = 0
    FAILED = 1  # something couldn't be done: a book or item failed, or FFmpeg is missing
    USAGE = 2  # bad options or config (as argparse), or nothing to work on
    BUSY = 75  # another run is working on the same folders (EX_TEMPFAIL: try again later)
    INTERRUPTED = 130  # Ctrl-C or SIGTERM (128 + SIGINT, as shells report it)


# --quiet: only warnings, errors and what was done; nothing when nothing was.
quiet: bool = False

# --debug (or AUDIOBOOK_TO_M4B_DEBUG=1): show every external command it runs.
debug = bool(os.environ.get("AUDIOBOOK_TO_M4B_DEBUG"))


def result(*args: object, **kw: Any) -> None:
    """Print what was asked for to stdout (shown even with --quiet)."""
    print(*args, **kw)


def say(*args: object, always: bool = False, **kw: Any) -> None:
    """Print progress to stderr, unless --quiet (always: print anyway, as
    for a question being asked or a book finishing)."""
    if always or not quiet:
        print(*args, file=sys.stderr, **kw)


def note(msg: str) -> None:
    say(f"note: {msg}")


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def error(msg: object) -> None:
    print(f"error: {msg}", file=sys.stderr)


def trace(line: str) -> None:
    if debug:
        print(line, file=sys.stderr, flush=True)
