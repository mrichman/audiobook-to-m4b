"""Audible's own files: .aa and .aax.

An .aa file (Audible's older format: MP3 or ACELP audio) needs nothing extra:
FFmpeg's aa demuxer carries the key that opens it. An .aax file is an MP4
whose AAC audio is encrypted with the Audible account's activation bytes, 8
hex digits given as activation_bytes in the config file (or
--activation-bytes). FFmpeg decrypts it when the key comes before the file:

- every ffmpeg and ffprobe command gets `-activation_bytes KEY` before each
  .aax input (with_key(), applied by util.Traced, which runs them all);
- a concat list names it on an `option activation_bytes KEY` line after the
  file (concat_option()).

Once decrypted, .aax audio is plain AAC, copied into the .m4b as it is.
Neither format plays in Apple Books, iOS players or Audiobookshelf.
(.aaxc files need a key per book from Audible's servers: not supported.)
"""

import re
from collections.abc import Sequence
from pathlib import Path

from .util import die

AUDIBLE_EXTS = frozenset({".aa", ".aax"})
KEY_OPTION = "-activation_bytes"
KEY_RE = re.compile(r"(?i)^[0-9a-f]{8}$")

activation_bytes: str | None = None  # set by cli.main from the options


def is_aax(p: str | Path) -> bool:
    return str(p).lower().endswith(".aax")


def is_audible(p: Path) -> bool:
    return p.suffix.lower() in AUDIBLE_EXTS


def check_key(value: str) -> str:
    """An activation_bytes value as given, if it's 8 hex digits."""
    if not KEY_RE.match(value.strip()):
        raise ValueError("activation bytes are 8 hex digits, such as 1a2b3c4d")
    return value.strip().lower()


def with_key(cmd: Sequence[str]) -> list[str]:
    """cmd with the activation bytes before each .aax input, if it's an ffmpeg
    or ffprobe command and they're set: ffmpeg's inputs follow -i; ffprobe's
    is its last argument (or follows -i)."""
    cmd = list(cmd)
    tool = Path(cmd[0]).name if cmd else ""
    if not activation_bytes or tool not in ("ffmpeg", "ffprobe"):
        return cmd
    out: list[str] = []
    for i, arg in enumerate(cmd):
        if i and is_aax(arg):
            if cmd[i - 1] == "-i":
                out[-1:-1] = [KEY_OPTION, activation_bytes]  # before the -i
            elif tool == "ffprobe" and i == len(cmd) - 1:
                out += [KEY_OPTION, activation_bytes]
        out.append(arg)
    return out


def masked(cmd: Sequence[str]) -> list[str]:
    """cmd as --debug shows it: the activation bytes hidden."""
    return ["XXXXXXXX" if i and cmd[i - 1] == KEY_OPTION else arg for i, arg in enumerate(cmd)]


def concat_option(path: Path) -> str:
    """The line a concat list needs after an .aax file's 'file' line."""
    return (
        f"option activation_bytes {activation_bytes}\n" if activation_bytes and is_aax(path) else ""
    )


def require_key(files: Sequence[Path]) -> None:
    """Stop if any file is an .aax and there's no key to open it."""
    locked = [f.name for f in files if is_aax(f)]
    if locked and not activation_bytes:
        die(
            f"{locked[0]} is an Audible .aax file, encrypted for its Audible account: "
            "set activation_bytes (the account's 8 hex digits) in the config file, "
            "or give --activation-bytes"
        )
