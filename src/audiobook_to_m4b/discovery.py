"""Finding a book's audio files and cover, and reading their streams."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
lazy from fractions import Fraction

from .constants import (
    AUDIO_EXTS,
    COVER_NAMES,
    DISC_RE,
    IMAGE_EXTS,
    LOSSLESS_CODECS,
    SKIP_DIRS,
    VIDEO_CODECS,
)
from .util import die, natural_key, run, tags_of


@dataclass
class Track:
    path: Path
    duration: float
    tags: dict[str, str]
    bit_rate: int | None
    sample_rate: int | None
    channels: int | None
    has_art: bool
    video: bool  # a real video track (an .mp4 that is a video)
    codec: str
    profile: str | None
    sample_fmt: str | None
    bits: int | None
    time_base: Fraction
    start_time: float  # >0 when the decoder trims encoder priming
    duration_estimated: bool  # no length header; ffprobe guessed from bitrate
    chapters: list[tuple[float, float, str]] = field(default_factory=list)

    @property
    def lossless(self) -> bool:
        return self.codec in LOSSLESS_CODECS or self.codec.startswith("pcm_")

    def stream_key(self) -> tuple:
        return (self.codec, self.profile, self.sample_rate, self.channels)


def is_audio(p: Path) -> bool:
    return p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")


def find_audio(d: Path, exclude: Path | None) -> list[Path]:
    """The book's audio files: the folder's own, then any CD1/Disc 2 folders'."""
    discs = sorted(
        (x for x in d.iterdir() if x.is_dir() and DISC_RE.match(x.name)),
        key=lambda x: natural_key(x.name),
    )
    every = [
        p
        for folder in (d, *discs)
        for p in sorted(folder.iterdir(), key=lambda p: natural_key(p.name))
        if p.is_file() and is_audio(p)
    ]
    files = [p for p in every if exclude is None or p.resolve() != exclude.resolve()]
    if not files and every:
        return every  # the output is the only input: converting it in place
    # An .m4b next to other audio is most likely a previous output.
    if any(p.suffix.lower() != ".m4b" for p in files):
        files = [p for p in files if p.suffix.lower() != ".m4b"]
    return files


def find_cover(d: Path) -> Path | None:
    if not d.is_dir():
        return None
    imgs = [
        p
        for p in d.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not p.name.startswith(".")
    ]
    if not imgs:
        return None
    for name in COVER_NAMES:
        for p in imgs:
            if p.stem.lower() == name:
                return p
    for p in imgs:
        if any(n in p.stem.lower() for n in COVER_NAMES):
            return p
    return max(imgs, key=lambda p: p.stat().st_size)


JUNK_MARKER_RE = re.compile(r"(?i)^(?:marker|cue|track)\s*\d+$")


def picture_stream(streams: list[dict]) -> dict | None:
    """The cover picture among a file's streams, if any."""
    return next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and (
                (s.get("disposition") or {}).get("attached_pic")
                or s.get("codec_name") not in VIDEO_CODECS
            )
        ),
        None,
    )


def is_video(streams: list[dict]) -> bool:
    """A moving-picture track, not cover art."""
    return any(
        s.get("codec_type") == "video"
        and s.get("codec_name") in VIDEO_CODECS
        and not (s.get("disposition") or {}).get("attached_pic")
        for s in streams
    )


def load_track(p: Path) -> Track:
    out = run(
        [
            "ffprobe",
            "-v",
            "warning",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(p),
        ]
    )
    if out.returncode != 0:
        die(f"ffprobe failed on {p.name}: {out.stderr.strip()}")
    info = json.loads(out.stdout)
    audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if audio is None:
        die(f"{p.name} has no audio stream")
    dur = info.get("format", {}).get("duration") or audio.get("duration")
    if dur is None:
        die(f"could not determine duration of {p.name}")
    br = audio.get("bit_rate") or info.get("format", {}).get("bit_rate")
    chapters = [
        (
            float(c["start_time"]),
            float(c["end_time"]),
            ((c.get("tags") or {}).get("title") or "").strip(),
        )
        for c in info.get("chapters", [])
    ]
    # Editing cues some productions leave in their MP3s ("Marker 7", "Marker
    # 5", ... at odd places), not chapters.
    if chapters and all(JUNK_MARKER_RE.match(t) for _, _, t in chapters):
        chapters = []
    return Track(
        path=p,
        duration=float(dur),
        tags=tags_of(info),
        bit_rate=int(br) if br else None,
        sample_rate=int(audio["sample_rate"]) if audio.get("sample_rate") else None,
        channels=audio.get("channels"),
        has_art=picture_stream(info.get("streams", [])) is not None,
        video=is_video(info.get("streams", [])),
        codec=audio.get("codec_name", "unknown"),
        profile=audio.get("profile"),
        sample_fmt=audio.get("sample_fmt"),
        bits=int(audio.get("bits_per_raw_sample") or audio.get("bits_per_sample") or 0) or None,
        time_base=Fraction(audio.get("time_base") or "1/1"),
        start_time=max(0.0, float(audio.get("start_time") or 0)),
        duration_estimated="estimating duration" in out.stderr.lower(),
        chapters=chapters,
    )


def packet_duration(t: Track) -> float:
    """Length of a file's audio as the sum of its packet durations.

    When packets are copied, this is how much time each file occupies in the
    output. It can be longer than the tagged duration (MP3 encoder priming
    and padding count here). Summed as exact integer ticks: ffprobe's
    duration_time is rounded to 6 decimals, which drifts by ~70 ms per hour.
    Plain-text output: an hour of MP3 is ~150k packets, too many for JSON.
    """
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
            str(t.path),
        ]
    )
    if out.returncode != 0:
        die(f"ffprobe failed reading packets of {t.path.name}: {out.stderr.strip()}")
    ticks = sum(int(x) for x in out.stdout.split() if x.isdigit())
    return float(ticks * t.time_base)


def decoded_duration(t: Track) -> float:
    """Length of a file's audio after decoding (encoder priming trimmed).

    ffprobe's duration is exact when the file has a length header (e.g.
    LAME/Xing for MP3). Without one it's a bitrate estimate; then nothing is
    trimmed either, so the packet sum is the true length.
    """
    if t.duration_estimated:
        return packet_duration(t) - t.start_time
    return t.duration


def timeline_position(file_starts: list[float], t: float) -> tuple[int, float]:
    """Which file a point on the output timeline falls in, and where."""
    i = max(j for j, fs in enumerate(file_starts) if fs <= t + 0.001)
    return i, max(0.0, t - file_starts[i])


def skip_dir(parent: Path, name: str) -> bool:
    return name.startswith(".") or name in SKIP_DIRS or (parent / name / ".ignore").exists()
