"""Output of builds running side by side (--jobs): each build's thread writes to its own log."""

import re
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, TextIO

ROUTE = threading.local()  # .log: the open log file of the build in this thread
builds_at_once: int = 1  # set by run_jobs (--jobs); read as routing.builds_at_once


class _RoutedBytes:
    def __init__(self, owner: Routed) -> None:
        self.owner: Routed = owner

    def write(self, b: bytes) -> int:
        log = getattr(ROUTE, "log", None)
        if log is None:
            return self.owner.real.buffer.write(b)
        # Keep whole lines only: ffmpeg's \r progress updates would fill the log.
        text = b.decode("utf-8", "replace")
        log.write("".join(x for x in re.split(r"(?<=[\r\n])", text) if not x.endswith("\r")))
        return len(b)

    def flush(self) -> None:
        log = getattr(ROUTE, "log", None)
        (log or self.owner.real.buffer).flush()


class Routed:
    """Stands in for sys.stdout/sys.stderr while builds run side by side: what
    a build's thread prints goes to its own log; the rest to the terminal."""

    def __init__(self, real: TextIO) -> None:
        self.real: TextIO = real
        self.buffer: _RoutedBytes = _RoutedBytes(self)

    def write(self, s: str) -> int:
        log = getattr(ROUTE, "log", None)
        return (log or self.real).write(s)

    def flush(self) -> None:
        (getattr(ROUTE, "log", None) or self.real).flush()

    def isatty(self) -> bool:  # no questions from a build that writes to a log
        return getattr(ROUTE, "log", None) is None and self.real.isatty()

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 -- whatever the stream has
        return getattr(self.real, name)


@contextmanager
def routed_output(on: bool = True) -> Generator[None]:
    """sys.stdout and sys.stderr routed (Routed) while builds run side by
    side, if on and not routed already; the streams there before afterwards."""
    if not on or isinstance(sys.stdout, Routed):
        yield
        return
    streams = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = Routed(sys.stdout), Routed(sys.stderr)
    try:
        yield
    finally:
        sys.stdout, sys.stderr = streams
