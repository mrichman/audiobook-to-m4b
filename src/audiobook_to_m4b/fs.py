"""File systems: building on local disk when the output is on a network share."""

import functools
import re
import shutil
from pathlib import Path
lazy import tempfile
lazy import time

from .output import say
from .probe import audit_probe
from .util import die, fmt_span, fmt_time, run

NETWORK_FS = {
    "smbfs",
    "cifs",
    "smb3",
    "nfs",
    "nfs4",
    "afpfs",
    "webdav",
    "fuse.sshfs",
    "sshfs",
    "macfuse",
    "9p",
}


@functools.cache
def mounts() -> list[tuple[str, str]]:
    """(mount point, file system type) for each mount, read once."""
    found: list[tuple[str, str]] = []
    try:
        for line in Path("/proc/mounts").read_text().splitlines():  # Linux
            f = line.split()
            if len(f) > 2:
                found.append((f[1].replace("\\040", " "), f[2]))
    except OSError:
        # macOS: "//user@nas/Audiobooks on /Volumes/Audiobooks (smbfs, nodev, ...)"
        matches = (
            re.match(r".* on (/.*?) \(([^,)]+)", x) for x in run(["mount"]).stdout.splitlines()
        )
        found += [(m[1], m[2]) for m in matches if m]
    return found


def fs_type(p: Path) -> str:
    """The file system type of the mount p is on ('' if unknown)."""
    while not p.exists() and p != p.parent:
        p = p.parent
    path = str(p.resolve())
    best = ("", "")
    for point, kind in mounts():
        if (path == point or path.startswith(point.rstrip("/") + "/")) and len(point) > len(
            best[0]
        ):
            best = (point, kind)
    return best[1]


def builds_locally(output: Path) -> bool:
    """Whether a build for output happens in the temp folder: when output is
    on a network share and the temp folder isn't."""
    return (
        fs_type(output.parent) in NETWORK_FS
        and fs_type(Path(tempfile.gettempdir())) not in NETWORK_FS
    )


def copy_over(partial: Path, output: Path) -> Path:
    """Copy a finished local build next to output, under its temporary name,
    and check the copy; returns the copy."""
    dest = output.with_name(partial.name)
    size = partial.stat().st_size
    say(f"  copying {size / 1e6:.0f} MB to {output.parent} ...")
    t0 = time.monotonic()
    try:
        shutil.copyfile(partial, dest)
    except OSError as e:
        dest.unlink(missing_ok=True)
        die(f"couldn't copy the finished book to {output.parent}: {e}")
    got = dest.stat().st_size
    if got != size:
        dest.unlink(missing_ok=True)
        die(f"the copy in {output.parent} is {got} bytes, the book {size}: nothing was replaced")
    a, b = (audit_probe(p) for p in (partial, dest))
    if abs(a["duration"] - b["duration"]) > 0.5 or a["chapters"] != b["chapters"]:
        dest.unlink(missing_ok=True)
        die(
            f"the copy in {output.parent} reads as {fmt_time(b['duration'])} with "
            f"{b['chapters']} chapters, the book {fmt_time(a['duration'])} with "
            f"{a['chapters']}: nothing was replaced"
        )
    say(f"  copied in {fmt_span(time.monotonic() - t0)}")
    partial.unlink(missing_ok=True)
    return dest
