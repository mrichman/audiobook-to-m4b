"""An .m4b's chapters as lines of text, to edit by hand: written out with
--chapters-out, changed in an editor, put back with --chapters-in.

    # comments and blank lines are ignored
    0:00:00 Opening Credits
    0:00:41.250 Chapter 1: The White Ape

Each line is a chapter's start (h:mm:ss, with .mmm for milliseconds) and its
title. Putting them back rewrites the file as --fill does: the audio is
copied, not re-encoded, and checked to be unchanged.
"""

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import difflib

from .constants import MP4_EXTS
from .media import probe_file
from .output import ExitCode, error, result, say
from .util import BookError, json_obj
lazy from .library.fill import rewrite_mp4  # only --chapters-in needs it

if TYPE_CHECKING:
    from .options import Options

type Chapter = tuple[float, float, str]  # start, end (seconds), title

STAMP_RE = re.compile(r"(?:(?P<h>\d+):)?(?P<m>\d{1,2}):(?P<s>\d{1,2}(?:\.\d{1,3})?)")
LINE_RE = re.compile(rf"^\s*(?P<stamp>{STAMP_RE.pattern})\s+(?P<title>\S.*?)\s*$")


def fmt_stamp(sec: float) -> str:
    """1:02:03, or 1:02:03.450 when it doesn't fall on a whole second."""
    ms = round(sec * 1000)
    s, ms = divmod(ms, 1000)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    out = f"{h:d}:{m:02d}:{s:02d}"
    return f"{out}.{ms:03d}" if ms else out


def parse_stamp(text: str) -> float:
    """Seconds from h:mm:ss or m:ss, either with a fraction ("0:41.25")."""
    m = STAMP_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f"not a time: {text!r}")
    minutes, seconds = int(m["m"]), float(m["s"])
    if seconds >= 60 or (m["h"] is not None and minutes >= 60):
        raise ValueError(f"not a time: {text!r}")
    return int(m["h"] or 0) * 3600 + minutes * 60 + seconds


def format_chapters(chapters: list[Chapter], name: str) -> str:
    lines = [
        f"# Chapters of {name}: each line is a start (h:mm:ss, .mmm for milliseconds)",
        "# and a title. Change, add or remove lines, then put them back with",
        "# --chapters-in. Lines starting with # are ignored.",
    ]
    lines += [f"{fmt_stamp(s)} {' '.join(t.split()) or '-'}" for s, _, t in chapters]
    return "\n".join(lines) + "\n"


def parse_chapters(text: str, duration: float) -> list[Chapter]:
    """The chapters a list describes, each ending where the next starts and
    the last at the end of the audio. ValueError names the line at fault."""
    starts: list[tuple[float, str]] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = LINE_RE.match(line)
        if not m:
            raise ValueError(f"line {n}: expected a time and a title, like '0:12:34 Title'")
        try:
            start = parse_stamp(m["stamp"])
        except ValueError as e:
            raise ValueError(f"line {n}: {e}") from None
        if not starts and start >= 0.001:
            raise ValueError(f"line {n}: the first chapter must start at 0:00:00")
        if starts and start <= starts[-1][0]:
            raise ValueError(
                f"line {n}: {fmt_stamp(start)} isn't after the chapter before it "
                f"({fmt_stamp(starts[-1][0])})"
            )
        if start >= duration:
            raise ValueError(
                f"line {n}: {fmt_stamp(start)} is past the end of the audio ({fmt_stamp(duration)})"
            )
        starts.append((0.0 if not starts else start, m["title"]))
    if not starts:
        raise ValueError("no chapters listed")
    ends = [s for s, _ in starts[1:]] + [duration]
    return [(s, e, t) for (s, t), e in zip(starts, ends)]


def chapters_of(info: dict[str, Any]) -> tuple[list[Chapter], float]:
    """A file's chapters and length, from ffprobe's JSON."""
    duration = float(json_obj(info, "format").get("duration") or 0)
    chapters: list[Chapter] = [
        (
            float(c["start_time"]),
            float(c["end_time"]),
            json_obj(c, "tags").get("title") or f"Chapter {i}",
        )
        for i, c in enumerate(info.get("chapters") or [], 1)
    ]
    return chapters, duration


def target_file(path: Path) -> Path:
    """The .m4b given, or the one in the folder given."""
    if path.is_file():
        if path.suffix.lower() not in MP4_EXTS:
            raise BookError(f"{path} isn't an .m4b (or .m4a/.mp4)")
        return path
    found = sorted(
        p
        for p in path.iterdir()
        if p.is_file() and p.suffix.lower() in MP4_EXTS and not p.name.startswith(".")
    )
    if len(found) != 1:
        raise BookError(
            f"{path} holds {len(found) or 'no'} .m4b files"
            + (f" ({', '.join(p.name for p in found[:3])})" if found else "")
            + "; name the one to work on"
        )
    return found[0]


def read_chapters(path: Path) -> tuple[list[Chapter], float]:
    pr = probe_file(path, errors_only=True)
    if not pr.ok:
        raise BookError(f"can't read {path}: {pr.stderr.strip()[-200:]}")
    return chapters_of(pr.info)


def same_chapters(a: list[Chapter], b: list[Chapter]) -> bool:
    return len(a) == len(b) and all(x[2] == y[2] and abs(x[0] - y[0]) < 0.001 for x, y in zip(a, b))


def chapters_out(path: Path, dest: str) -> None:
    """Write the file's chapters to dest ('-': standard output)."""
    chapters, _ = read_chapters(path)
    text = format_chapters(chapters, path.name)
    if dest == "-":
        sys.stdout.write(text)
        return
    Path(dest).expanduser().write_text(text, encoding="utf-8")
    say(f"Wrote {len(chapters)} chapter(s) of {path.name} to {dest}")


def chapters_in(path: Path, src: str, args: Options) -> bool:
    """Give the file the chapters listed in src ('-': standard input).
    True if the file was rewritten."""
    text = sys.stdin.read() if src == "-" else Path(src).expanduser().read_text(encoding="utf-8")
    old, duration = read_chapters(path)
    try:
        new = parse_chapters(text, duration)
    except ValueError as e:
        raise BookError(f"{src}: {e}") from None
    if same_chapters(old, new):
        result(f"{path.name}: its chapters are already as listed; nothing to do")
        return False
    diff = difflib.unified_diff(
        format_chapters(old, path.name).splitlines()[3:],
        format_chapters(new, path.name).splitlines()[3:],
        lineterm="",
        n=0,
    )
    result(f"{path.name}: {len(old)} chapter(s) -> {len(new)}")
    for line in diff:
        if not line.startswith(("---", "+++", "@@")):
            result(f"  {line}")
    if args.dry_run:
        return False
    rewrite_mp4(path, new, None)
    say(f"Rewrote {path} with the new chapters (the audio checked unchanged)", always=True)
    return True


def run_chapter_edit(root: Path, args: Options) -> tuple[int, list[Path]]:
    """--chapters-out or --chapters-in on the .m4b at root (or in it): the
    exit status and the files rewritten."""
    try:
        path = target_file(root)
        if args.chapters_out:
            chapters_out(path, args.chapters_out)
            return ExitCode.OK, []
        assert args.chapters_in  # one or the other, as parse_args checked
        return ExitCode.OK, [path] if chapters_in(path, args.chapters_in, args) else []
    except (BookError, OSError) as e:
        error(e)
        return ExitCode.FAILED, []
