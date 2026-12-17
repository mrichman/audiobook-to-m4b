"""What ffprobe says about a file: its format, streams, tags and chapters,
and how long its packets add up to.

Planning a book, auditing a library and checking a finished file all start
from these calls. Tests stand in for them with the fake_media fixture, so the
logic built on top (reading tags, picking chapters, planning a book) can be
tested from a description of the files, without FFmpeg or real audio.
"""

import functools
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import run


@dataclass(frozen=True)
class Probe:
    info: dict[str, Any] = field(default_factory=dict)  # ffprobe's JSON: format, streams, chapters
    ok: bool = True  # ffprobe exited 0
    stderr: str = ""  # its warnings, or why it failed


def probe_file(path: Path, *, errors_only: bool = False) -> Probe:
    """ffprobe's view of path. errors_only: leave out warnings, such as the
    "estimating duration from bitrate" that planning wants to see."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error" if errors_only else "warning",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ]
    )
    info: dict[str, Any]
    try:
        info = json.loads(out.stdout or "{}")
    except ValueError:
        info = {}
    return Probe(info, out.returncode == 0, out.stderr)


def packet_ticks(path: Path) -> int | None:
    """The sum of the first audio stream's packet durations, in its time base
    (None if ffprobe fails). Plain-text output: an hour of MP3 is ~150k
    packets, too many for JSON."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "packet=duration",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    if out.returncode != 0:
        return None
    return sum(int(x) for x in out.stdout.split() if x.isdigit())


@functools.cache
def ffmpeg_release() -> str | None:
    """FFmpeg's version as it prints it: "9.1", "n8.0.1", "N-118896-g..." (a
    development build); None if it doesn't run."""
    try:
        first = (run(["ffmpeg", "-version"]).stdout or "").partition("\n")[0]
    except OSError:
        return None
    m = re.match(r"ffmpeg version (\S+)", first)
    return m[1] if m else None


def ffmpeg_version() -> tuple[int, int] | None:
    """FFmpeg's release number; None for a development build."""
    m = re.match(r"n?(\d+)\.(\d+)", ffmpeg_release() or "")
    return (int(m[1]), int(m[2])) if m else None


# Whisper commands, best first: mlx-whisper runs on Apple Silicon's GPU, several
# times faster than OpenAI's on the CPU; both give the same word-timed JSON.
WHISPER_COMMANDS = ("mlx_whisper", "whisper")


def find_whisper(command: str | None = None) -> str | None:
    """The Whisper command to run: the one asked for (--whisper), else the
    first of WHISPER_COMMANDS on PATH."""
    if command:
        return shutil.which(command)
    return next((exe for c in WHISPER_COMMANDS if (exe := shutil.which(c))), None)


def is_mlx_whisper(exe: str | Path) -> bool:
    return "mlx" in Path(exe).name.casefold()


def script_python(exe: Path) -> list[str] | None:
    """The interpreter a Python command's #! line runs it with (with any
    arguments there); None if it isn't plain to see."""
    try:
        with exe.open("rb") as f:
            first = f.readline(300).decode("utf-8", "replace").strip()
    except OSError:
        return None
    if not first.startswith("#!") or "python" not in first:
        return None
    return first[2:].split()


def whisper_version(exe: Path) -> str | None:
    """mlx-whisper's or openai-whisper's version, asked of the Python its
    command runs with (neither command has --version); None if that isn't
    plain to see."""
    python = script_python(exe)
    if python is None:
        return None
    dist = "mlx-whisper" if is_mlx_whisper(exe) else "openai-whisper"
    out = run([*python, "-c", f"import importlib.metadata as m; print(m.version({dist!r}))"])
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None
