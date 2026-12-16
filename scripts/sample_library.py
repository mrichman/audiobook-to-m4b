"""Make a sample audiobook library to try audiobook-to-m4b on, without real books.

DIR/library holds a book for most problems the audit reports (and one with
none); DIR/downloads holds folders of files to build with --batch. The audio
is generated tones, so the whole thing takes a few seconds and a few MB.

    just sample-library /tmp/abooks
    audiobook-to-m4b /tmp/abooks/library --audit --collection-folder "Star Wars"
    audiobook-to-m4b /tmp/abooks/library --audit --fix all --organize --clean -n
    audiobook-to-m4b /tmp/abooks/downloads --batch -n

Needs ffmpeg on PATH. Refuses to write into a folder that isn't empty.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mutagen.mp4 import MP4, MP4FreeForm

RATE = 22050


def ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def tags(**kv: str) -> list[str]:
    return [x for k, v in kv.items() for x in ("-metadata", f"{k}={v}")]


def image(out: Path, size: int, color: str = "steelblue") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={size}x{size}", "-frames:v", "1", out)
    return out


def tone(seconds: float, freq: int) -> list[str]:
    return ["-f", "lavfi", "-i", f"sine=f={freq}:r={RATE}:d={seconds}"]


def mp3(out: Path, seconds: float, freq: int, **meta: str) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg(*tone(seconds, freq), "-ac", "1", "-c:a", "libmp3lame", "-b:a", "32k", *tags(**meta),
           out)  # fmt: skip
    return out


def m4b(
    out: Path,
    seconds: float,
    freq: int,
    *,
    codec: str = "aac",
    chapters: int = 0,
    cover: Path | None = None,
    **meta: str,
) -> Path:
    """An .m4b of AAC (or, with codec="mp3", MP3, which Apple can't play)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        ffmeta = Path(tmp) / "meta.txt"
        lines = [";FFMETADATA1"]
        for i in range(chapters):
            a, b = seconds * i / chapters, seconds * (i + 1) / chapters
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={a * 1000:.0f}",
                      f"END={b * 1000:.0f}", f"title=Chapter {i + 1}"]  # fmt: skip
        ffmeta.write_text("\n".join(lines) + "\n")
        args: list[str | Path] = [*tone(seconds, freq), "-i", ffmeta]
        if cover:
            args += ["-i", cover]
        args += ["-map", "0:a", "-map_chapters", "1"]
        if cover:
            args += ["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
        enc = ["-c:a", "libmp3lame"] if codec == "mp3" else ["-c:a", "aac"]
        ffmpeg(*args, "-ac", "1", *enc, "-b:a", "32k", *tags(**meta), "-f", "mp4", out)
    return out


def series(path: Path, name: str, part: int) -> None:
    """Series tags as audiobook-to-m4b writes them (ffmpeg's muxer drops them)."""
    mp4 = MP4(path)
    assert mp4.tags is not None
    mp4.tags["\xa9mvn"] = [name]
    mp4.tags["\xa9mvi"] = [part]
    mp4.tags["----:com.apple.iTunes:SERIES"] = [MP4FreeForm(name.encode())]
    mp4.tags["----:com.apple.iTunes:SERIES-PART"] = [MP4FreeForm(str(part).encode())]
    mp4.save()  # pyright: ignore[reportUnknownMemberType]  # mutagen: untyped


def library(root: Path, art: Path) -> None:
    good, small = image(art / "good.jpg", 1000), image(art / "small.jpg", 300, "tomato")

    # No problems: one AAC .m4b with chapters and a large cover.
    m4b(root / "Ann Lee/Sky/Sky.m4b", 30, 440, chapters=3, cover=good,
        title="Sky", album="Sky", artist="Ann Lee", album_artist="Ann Lee")  # fmt: skip
    # Separate MP3s on two discs.
    for disc in (1, 2):
        mp3(root / f"Ann Lee/River/CD{disc}/01.mp3", 12, 330 + disc,
            title=f"River {disc}", album="River", artist="Ann Lee", track=str(disc))  # fmt: skip
    shutil.copy(good, root / "Ann Lee/River/cover.jpg")
    # Loose in the author folder, MP3 inside .m4b, a title with download details.
    m4b(root / "John Park/Saturn Gate (Unabridged).m4b", 20, 550, codec="mp3", cover=good,
        title="Saturn Gate (Unabridged)", album="Saturn Gate", artist="John Park")  # fmt: skip
    # Two books loose in one author folder.
    for i, title in enumerate(("One", "Two")):
        m4b(root / f"Bo Day/{title}.m4b", 15, 600 + i * 50, chapters=2, cover=good,
            title=title, album=title, artist="Bo Day")  # fmt: skip
    # One book split across two folders.
    for disc, files in ((1, 2), (2, 1)):
        for n in range(1, files + 1):
            mp3(root / f"Cy Moor/Long Road CD{disc}/{n:02}.mp3", 10, 220 + disc * 10 + n,
                title=f"Long Road {disc}-{n}", album="Long Road", artist="Cy Moor")  # fmt: skip
    # The same recording twice.
    echo = m4b(root / "Di Fox/Echo/Echo.m4b", 18, 700, chapters=2, cover=good,
               title="Echo", album="Echo", artist="Di Fox")  # fmt: skip
    (root / "Di Fox/Echo (2)").mkdir()
    shutil.copy(echo, root / "Di Fox/Echo (2)/Echo.m4b")
    # Tags that say nothing, no cover, no chapters; download leftovers beside it.
    m4b(root / "Ed Gray/Harbor/Harbor.m4b", 25, 480, title="Track 01", artist="Unknown Artist")
    (root / "Ed Gray/Harbor/release.nfo").write_text("Ripped by someone\n")
    (root / "Ed Gray/Harbor/Harbor.torrent").write_bytes(b"d8:announce0:e")
    partial = root / "Ed Gray/Harbor/.Harbor.partial.m4b"
    shutil.copy(root / "Ed Gray/Harbor/Harbor.m4b", partial)
    old = partial.stat().st_mtime - 2 * 3600  # a build killed hours ago, not one running
    os.utime(partial, (old, old))
    # A folder without audio: notes and a picture only.
    (root / "Fay Hill/Lost Notes").mkdir(parents=True)
    (root / "Fay Hill/Lost Notes/info.nfo").write_text("nothing here\n")
    shutil.copy(small, root / "Fay Hill/Lost Notes/cover.jpg")
    # Author/Series/N - Title, with a series tag that disagrees and a small cover.
    first = m4b(root / "Gil Ray/Starfall/1 - First Light/First Light.m4b", 20, 520,
                chapters=2, cover=small, title="First Light", album="First Light",
                artist="Gil Ray")  # fmt: skip
    series(first, "Moonrise", 3)
    # An .m4b next to the separate files it was made from.
    for n in (1, 2):
        mp3(root / f"Hal Ito/Mixed/{n:02}.mp3", 10, 400,
            title=f"Mixed {n}", album="Mixed", artist="Hal Ito")  # fmt: skip
    m4b(root / "Hal Ito/Mixed/Mixed.m4b", 20, 400, chapters=2, cover=good,
        title="Mixed", album="Mixed", artist="Hal Ito")  # fmt: skip
    # A video file where a book should be.
    (root / "Ivy North/Film").mkdir(parents=True)
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x120:d=5", *tone(5, 300), "-c:v", "mpeg4",
           "-c:a", "aac", "-shortest", root / "Ivy North/Film/Film.mp4")  # fmt: skip
    # A franchise folder (use --collection-folder "Star Wars"): the author tag
    # only names the collection.
    m4b(root / "Star Wars/Kenobi/Kenobi.m4b", 20, 660, chapters=2, cover=good,
        title="Kenobi", album="Kenobi", artist="Star Wars")  # fmt: skip
    # Loose at the top of the library.
    mp3(root / "Stray Chapter.mp3", 8, 500, title="Stray Chapter", artist="Nobody")


def downloads(root: Path, art: Path) -> None:
    # Tagged MP3s with a cover: "Author - Title" folder.
    for n in range(1, 4):
        mp3(root / f"Jo Kim - Night Train/{n:02} Night Train.mp3", 12, 300 + 20 * n,
            title=f"Chapter {n}", album="Night Train", artist="Jo Kim", track=str(n))  # fmt: skip
    shutil.copy(art / "good.jpg", root / "Jo Kim - Night Train/cover.jpg")
    # No tags at all: everything comes from the folder and file names.
    for n in (1, 2):
        mp3(root / f"Lu Vance - Quiet Hours/Part {n}.mp3", 15, 260 + 40 * n)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("dir", type=Path, help="where to make library/ and downloads/")
    dest: Path = ap.parse_args().dir.expanduser().resolve()
    if not shutil.which("ffmpeg"):
        print("error: ffmpeg not found on PATH", file=sys.stderr)
        return 1
    if dest.exists() and any(dest.iterdir()):
        print(f"error: {dest} isn't empty; give a new or empty folder", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        library(dest / "library", Path(tmp))
        downloads(dest / "downloads", Path(tmp))
    print(f"made {dest}/library and {dest}/downloads")
    return 0


if __name__ == "__main__":
    sys.exit(main())
