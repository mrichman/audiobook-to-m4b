"""What ffprobe says about a file (its format, streams, tags and chapters,
and how long its packets add up to), and what FFmpeg measures in its audio
(silences, loudness, a checksum).

Planning a book, auditing a library and checking a finished file all start
from these calls. Tests stand in for them (probe_file and packet_ticks with
the fake_media fixture, the others with patch_all), so the logic built on top
(reading tags, picking chapters, planning and checking a book) can be tested
without FFmpeg or real audio. What reads FFmpeg's output is a function of its
own (parse_silences, parse_loudness), tested on output FFmpeg printed.
"""

import functools
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import BookError, run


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


def detect_silence(
    path: Path, noise_db: float, min_len: float, length: float | None = None
) -> list[tuple[float, float]]:
    """(start, end) of each stretch of silence in path's first audio stream,
    in seconds: quieter than noise_db for min_len seconds or more."""
    out = run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_len}",
            "-f",
            "null",
            "-",
        ]
    )
    return parse_silences(out.stderr, length)


def parse_silences(stderr: str, length: float | None = None) -> list[tuple[float, float]]:
    """The stretches silencedetect reported, as (start, end). A start with
    no end after it (a silence that runs to the end of the file, when FFmpeg
    doesn't report its end) ends at length, or is left out without one."""
    found: list[tuple[float, float]] = []
    start = None
    for m in re.finditer(r"silence_(start|end): (-?[\d.]+)", stderr):
        if m.group(1) == "start":
            start = float(m.group(2))
        elif start is not None:
            found.append((start, float(m.group(2))))
            start = None
    if start is not None and length is not None:
        found.append((start, length))
    return found


def measure_loudness(concat: Path, target: float = -18.0) -> dict[str, Any]:
    """loudnorm's first pass over the files a concat list names: what it
    measured (input_i, input_tp, input_lra, input_thresh, target_offset, as
    the strings FFmpeg prints), for the second pass to correct with."""
    out = run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat),
            "-map",
            "0:a:0",
            "-af",
            f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ]
    )
    return parse_loudness(out.stderr)


def parse_loudness(stderr: str) -> dict[str, Any]:
    """The JSON loudnorm prints after its own log line (print_format=json)."""
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.DOTALL)
    if not m:
        raise BookError("couldn't measure loudness")
    return json.loads(m.group(0))


def audio_md5(inputs: list[str], codec_args: list[str]) -> str:
    """MD5 of the first audio stream of the input (inputs: ffmpeg's options
    for it, ending in -i FILE) as codec_args turn it out: -c copy hashes the
    packets as stored, a PCM codec the decoded samples. "" if ffmpeg fails."""
    out = run(
        [
            "ffmpeg",
            "-v",
            "error",
            *inputs,
            "-map",
            "0:a:0",
            *codec_args,
            "-f",
            "hash",
            "-hash",
            "md5",
            "-",
        ]
    )
    return out.stdout.strip()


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
