"""Running ffmpeg and choosing how to encode the audio."""

import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast
lazy from collections import deque

from . import output
from .constants import APPLE_PLAYABLE, COPY_MUXER
from .output import note, warn
from .util import BookError, Traced, die, run

if TYPE_CHECKING:
    import io

    from .discovery import Track
    from .options import Options


# ffmpeg messages that are expected and harmless here. "Estimating duration"
# comes from inputs without a length header; the script gives the concat
# demuxer exact lengths, so ffmpeg's estimate is never used.
FFMPEG_NOISE = (b"Estimating duration from bitrate", b"codec frame size is not set")
# A damaged frame in the source makes the decoder print these two lines; it
# skips the frame (as any player would). Counted and summarized instead.
DECODE_ERRORS = (b"Header missing", b"Error submitting packet to decoder")


def run_ffmpeg(
    cmd: list[str], echo: bool = True, procs: set[subprocess.Popen[bytes]] | None = None
) -> tuple[int, int, list[str]]:
    """Run ffmpeg, passing its stderr through live minus known noise (or,
    with echo=False, only keeping its last messages).

    Returns (exit status, number of damaged source frames skipped, its last
    few messages, which say why when it fails). procs, if given, holds the
    process while it runs, so the caller can stop it.
    """
    with Traced(cmd) as t:
        proc = subprocess.Popen(t.cmd, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        result = _run_piped(proc, echo, procs)
        t.rc = result[0]
        return result


def _run_piped(
    proc: subprocess.Popen[bytes], echo: bool, procs: set[subprocess.Popen[bytes]] | None
) -> tuple[int, int, list[str]]:
    assert proc.stderr is not None
    with LIVE_LOCK:
        LIVE.add(proc)
        if procs is not None:
            procs.add(proc)
    try:
        return _pipe_ffmpeg(proc, echo)
    except BaseException:
        proc.terminate()  # interrupted: don't leave ffmpeg writing on its own
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    finally:
        with LIVE_LOCK:
            LIVE.discard(proc)
            if procs is not None:
                procs.discard(proc)


def ffmpeg_failure(rc: int, last: list[str]) -> str:
    """One line saying why ffmpeg failed, then its last messages."""
    why = next(
        (
            m
            for m in reversed(last)
            if not m.startswith(("size=", "frame="))
            and m not in ("Conversion failed!", "Exiting normally, received signal 15.")
        ),
        last[-1] if last else "",
    )
    why = re.sub(r"^\[[^]]*@ 0x[0-9a-f]+\] ", "", why)  # "[out#0/ipod @ 0x..] "
    if rc < 0:
        why = f"stopped by signal {-rc}" + (f"; last message: {why}" if why else "")
    head = f"ffmpeg failed (status {rc})" + (f": {why}" if why else "")
    return "\n  ".join([head, *last]) if len(last) > 1 else head


# Encodes running now, so an interruption can stop all of them.
LIVE: set[subprocess.Popen[bytes]] = set()
LIVE_LOCK = threading.Lock()


def stop_encodes() -> None:
    with LIVE_LOCK:
        for proc in LIVE:
            proc.terminate()


def _pipe_ffmpeg(proc: subprocess.Popen[bytes], echo: bool = True) -> tuple[int, int, list[str]]:
    out = sys.stderr.buffer
    # Popen(stderr=PIPE) gives a buffered reader; its type says only IO.
    err = cast("io.BufferedReader", proc.stderr)
    buf = b""
    damaged = 0
    last: deque[str] = deque(maxlen=4)  # the last messages, not progress lines

    def keep(line: bytes) -> bool:
        nonlocal damaged
        if any(n in line for n in DECODE_ERRORS):
            damaged += line.count(b"Header missing")
            return False
        return not any(n in line for n in FFMPEG_NOISE)

    # Split after each \r or \n so the \r-terminated progress line still
    # updates in place.
    while chunk := err.read1(8192):
        *lines, buf = re.split(rb"(?<=[\r\n])", buf + chunk)
        kept = [ln for ln in lines if keep(ln)]
        last.extend(
            t
            for ln in kept
            if not ln.endswith(b"\r") and (t := ln.decode("utf-8", "replace").strip())
        )
        if echo and not output.quiet:
            out.write(b"".join(kept))
            out.flush()
    if buf and keep(buf):
        if echo and not output.quiet:
            out.write(buf)
            out.flush()
        if t := buf.decode("utf-8", "replace").strip():
            last.append(t)
    return proc.wait(), damaged, list(last)


def mp4_cover(image: Path, tmpd: Path) -> Path | None:
    """The cover as a JPEG or PNG, the only pictures an MP4 can hold.

    Judged by what the file holds, not its name: a GIF or BMP saved as .jpg
    would otherwise stop the muxer before it writes anything.
    """
    codec = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "csv=p=0",
            str(image),
        ]
    ).stdout.strip()
    if codec in ("mjpeg", "png"):
        return image
    out = tmpd / "cover-converted.jpg"
    rc = run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(image),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            "-f",
            "image2",
            "-c:v",
            "mjpeg",
            "-pix_fmt",
            "yuvj420p",
            str(out),
        ]
    ).returncode
    if rc != 0 or not out.exists():
        warn(
            f"the cover {image.name} is {codec or 'unreadable'} and couldn't be "
            "converted to JPEG; leaving it out"
        )
        return None
    note(f"the cover {image.name} is {codec}; converted it to JPEG")
    return out


def extract_cover(track: Path, tmpd: Path) -> Path | None:
    """Save the picture embedded in an audio file to an image file.

    Used instead of mapping the picture stream from the audio file: an
    attached picture carries its demuxer's timebase, which makes the muxer
    overflow the chapter track on long chapters.
    """
    codec = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "csv=p=0",
            str(track),
        ]
    ).stdout.strip()
    image = tmpd / ("cover.png" if codec == "png" else "cover.jpg")
    rc = run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(track),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-frames:v",
            "1",
            "-f",
            "image2",
            str(image),
        ]
    ).returncode
    if rc != 0 or not image.exists():
        warn("couldn't extract the embedded cover")
        return None
    return image


def available_encoders() -> set[str]:
    out = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    return {m.group(1) for m in re.finditer(r"^\s*A[A-Z.]{5}\s+(\S+)", out, re.MULTILINE)}


def pick_aac_encoder(requested: str | None) -> str:
    available = available_encoders()
    if requested:
        if requested not in available:
            die(f"encoder {requested!r} not available in this ffmpeg")
        return requested
    for enc in ("libfdk_aac", "aac_at", "aac"):
        if enc in available:
            return enc
    raise BookError("no AAC encoder found in ffmpeg")


def copy_blocker(tracks: list[Track]) -> str | None:
    """Why the inputs can't be stream-copied, or None if they can."""
    codecs = {t.codec for t in tracks}
    if len(codecs) > 1:
        return f"inputs use different codecs ({', '.join(sorted(codecs))})"
    codec = next(iter(codecs))
    if codec not in COPY_MUXER:
        return f"{codec} can't be stored in an .m4b as is"
    if len({t.stream_key() for t in tracks}) > 1:
        return "inputs differ in sample rate, channels or codec profile"
    return None


@dataclass
class AudioPlan:
    mode: str  # copy | alac | aac
    muxer: str  # ipod | mp4
    args: list[str]  # ffmpeg audio options
    summary: str
    pcm: str | None = None  # PCM codec that proves an ALAC encode lossless
    sample_rate: int = 0
    channels: int = 0


def plan_audio(tracks: list[Track], args: Options) -> AudioPlan:
    t0 = tracks[0]
    blocker = copy_blocker(tracks)
    mode = args.audio
    if mode == "auto":
        # MP3 could be copied, but iOS/Apple players can't decode MP3 in MP4.
        if blocker is None and t0.codec in APPLE_PLAYABLE and args.normalize is None:
            mode = "copy"
        else:
            mode = "alac"
            why = (
                "--normalize changes the audio"
                if args.normalize is not None and blocker is None and t0.codec in APPLE_PLAYABLE
                else blocker or f"{t0.codec} in an .m4b won't play on Apple devices"
            )
            note(
                f"{why}; encoding to lossless ALAC"
                + (
                    ""
                    if args.normalize is not None
                    else " (--audio copy keeps the original frames instead)"
                )
                + "."
            )
    if mode == "copy":
        if blocker:
            die(
                f"can't copy the audio: {blocker}. Use --audio alac (lossless) "
                "or --audio aac (lossy)."
            )
        if args.normalize is not None:
            die("--normalize re-encodes the audio; use it with --audio alac or aac")
        if args.bitrate or args.sample_rate or args.channels or args.encoder:
            die("--bitrate/--sample-rate/--channels/--encoder need --audio aac or alac")
        layout = "mono" if t0.channels == 1 else f"{t0.channels} ch"
        # The setts filter only rewrites timestamps into a 1/sample_rate
        # timebase; the audio bytes are untouched. Without it MP3 keeps a
        # 1/14112000 timebase and long chapters overflow the MP4 chapter track.
        copy_args = ["-c:a", "copy", "-bsf:a", f"setts=time_base=1/{t0.sample_rate}"]
        return AudioPlan(
            "copy",
            COPY_MUXER[t0.codec],
            copy_args,
            f"copy {t0.codec} unchanged ({t0.sample_rate} Hz, {layout}, no re-encoding)",
            sample_rate=t0.sample_rate or 0,
            channels=t0.channels or 0,
        )

    channels = args.channels or max((t.channels or 2) for t in tracks)
    sample_rate = args.sample_rate or max((t.sample_rate or 44100) for t in tracks)
    if any(t.sample_rate != sample_rate for t in tracks):
        note(f"resampling some inputs to {sample_rate} Hz.")
    layout = "mono" if channels == 1 else "stereo" if channels == 2 else f"{channels} ch"
    loud = f", normalized to {args.normalize:g} LUFS" if args.normalize is not None else ""

    if mode == "alac":
        if args.bitrate or args.encoder:
            die("--bitrate/--encoder apply only to --audio aac")
        # 16-bit unless a lossless source has more resolution. Decoded MP3/AAC
        # gains nothing from 24-bit storage but doubles the size.
        sixteen = not any(t.lossless and (t.bits or 16) > 16 for t in tracks)
        return AudioPlan(
            "alac",
            "ipod",
            [
                "-c:a",
                "alac",
                "-sample_fmt",
                "s16p" if sixteen else "s32p",
                "-ar",
                str(sample_rate),
                "-ac",
                str(channels),
            ],
            f"ALAC lossless, {16 if sixteen else 24}-bit, {sample_rate} Hz, {layout}{loud}",
            pcm="pcm_s16le" if sixteen else "pcm_s24le",
            sample_rate=sample_rate,
            channels=channels,
        )

    channels = min(channels, 2)
    layout = "mono" if channels == 1 else "stereo"
    encoder = pick_aac_encoder(args.encoder)
    if args.bitrate:
        bitrate = args.bitrate
    else:
        src = max((t.bit_rate or 0) for t in tracks) // 1000
        cap = 64 if channels == 1 else 128
        floor = 32 if channels == 1 else 64
        bitrate = f"{max(floor, min(src or cap, cap))}k"
    return AudioPlan(
        "aac",
        "ipod",
        ["-c:a", encoder, "-b:a", bitrate, "-ar", str(sample_rate), "-ac", str(channels)],
        f"AAC via {encoder}, {bitrate}, {sample_rate} Hz, {layout}{loud} (LOSSY re-encode)",
        sample_rate=sample_rate,
        channels=channels,
    )
