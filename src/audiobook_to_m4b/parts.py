"""Encoding one long book in pieces on several cores and joining them seamlessly."""

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
lazy import bisect
lazy import itertools
lazy import time
lazy from concurrent.futures import ThreadPoolExecutor

from . import routing
from .encode import LIVE_LOCK, ffmpeg_failure, run_ffmpeg
from .output import say
from .routing import ROUTE
from .util import die, fmt_span, fmt_time, run

if TYPE_CHECKING:
    import subprocess

    from .options import Options
    from .plan import BookPlan


# ---- one book on several cores
#
# An encoder uses one core, so a 40-hour book takes hours even on a machine
# with eight. Cut the decoded audio into pieces, encode them side by side and
# join them, without a gap or a click at the joins:
#
# AAC: an encoder emits one packet per 1024 samples, the first ones covering
# its start-up delay ("priming"). A piece starting at a multiple of 1024
# samples gives packets on the same grid as one long encode, so piece k's
# packet j is the whole book's packet start/1024 + j. Each piece is encoded
# with 16 packets (0.37 s) of the neighbouring audio on both sides, so the
# encoder has warmed up and isn't winding down where it counts, and only its
# own packets are kept (ffmpeg's noise filter drops the rest by number).
# The kept packets are joined as raw ADTS, which is just one frame after
# another, then muxed with the start shifted by the encoder's delay, so the
# MP4 gets the same edit list a one-piece encode writes. Measured against
# one-piece encodes: the same number of samples, and differences at the joins
# no larger than the encoder's own noise.
#
# ALAC: lossless, no priming, and every 4096-sample frame stands alone, so
# pieces cut at multiples of 4096 join exactly; the usual check that the
# decoded audio equals the decoded source proves it.

PART_MIN_SECONDS = 1800  # no piece shorter than this; shorter books stay whole
PART_OVERLAP = 16  # AAC packets of context on each side of a piece
_DELAYS: dict[str, int] = {}  # AAC encoder -> its start-up delay in samples


def encode_parts(plan: BookPlan, args: Options, decoded: list[tuple[Path, int]]) -> int:
    """How many pieces to encode this book in (1: in one piece)."""
    if plan.audio.mode not in ("aac", "alac") or not decoded or args.normalize is not None:
        return 1  # loudnorm keeps state across the whole book
    if any(t.sample_rate != plan.audio.sample_rate for t in plan.tracks):
        return 1  # a resampler between the cut and the encoder would move the grid
    cores = args.cores or os.process_cpu_count() or 1
    spare = max(1, cores // max(1, routing.builds_at_once))
    return max(1, min(spare, int(plan.total // PART_MIN_SECONDS), 16))


def aac_delay(audio_args: list[str], tmpd: Path) -> int:
    """The encoder's start-up delay in samples, read from the edit list of a
    tiny encode (libfdk_aac 2048, FFmpeg's aac 1024, aac_at 2112)."""
    enc = audio_args[audio_args.index("-c:a") + 1]
    if enc not in _DELAYS:
        probe = tmpd / "delay.m4a"
        r = run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=44100:cl=stereo",
                "-t",
                "0.5",
                *audio_args,
                "-f",
                "ipod",
                str(probe),
            ]
        )
        data = probe.read_bytes() if r.returncode == 0 and probe.exists() else b""
        probe.unlink(missing_ok=True)
        i = data.find(b"elst")
        if i < 0:
            die(f"couldn't learn {enc}'s start-up delay")
        version, count = data[i + 4], int.from_bytes(data[i + 8 : i + 12], "big")
        at = i + 12 + (8 if version else 4)  # media_time of the first entry
        delay = int.from_bytes(data[at : at + (8 if version else 4)], "big", signed=True)
        if count < 1 or not 0 <= delay < 10000:
            die(f"couldn't learn {enc}'s start-up delay")
        _DELAYS[enc] = delay
    return _DELAYS[enc]


def adts_frames(path: Path) -> int:
    """Number of ADTS frames in a raw AAC file (each holds 1024 samples)."""
    data, n, i = path.read_bytes(), 0, 0
    while i + 7 <= len(data):
        if data[i] != 0xFF or data[i + 1] & 0xF0 != 0xF0:
            die(f"{path.name} isn't a clean ADTS stream")
        length = ((data[i + 3] & 3) << 11) | (data[i + 4] << 3) | (data[i + 5] >> 5)
        if length < 7:
            die(f"{path.name} isn't a clean ADTS stream")
        i += length
        n += 1
    return n


def encode_in_parts(
    plan: BookPlan, decoded: list[tuple[Path, int]], n: int, tmpd: Path
) -> tuple[list[str], str]:
    """Encode the decoded files in n pieces at once and join them; returns
    the ffmpeg input options for the joined audio and the setts bitstream
    filter to copy it with."""
    aac = plan.audio.mode == "aac"
    frame = 1024 if aac else 4096
    total = sum(k for _, k in decoded)
    file_starts = list(itertools.accumulate((k for _, k in decoded), initial=0))
    cuts = [0, *(round(total * k / n / frame) * frame for k in range(1, n)), total]
    pad = PART_OVERLAP * frame if aac else 0
    delay = aac_delay(plan.audio.args, tmpd) if aac else 0
    say(f"Encoding in {n} parts at once ...")

    def piece(k: int) -> Path:
        a = max(0, cuts[k] - pad)
        e = min(total, cuts[k + 1] + pad) if k < n - 1 else total
        first = bisect.bisect_right(file_starts, a) - 1
        last = bisect.bisect_left(file_starts, e) - 1
        lst = tmpd / f"part{k}.txt"
        lst.write_text(
            "ffconcat version 1.0\n"
            + "".join(f"file '{p}'\n" for p, _ in decoded[first : last + 1]),
            encoding="utf-8",
        )
        base = file_starts[first]
        trim = (
            f"asetpts=N/SR/TB,atrim=start_sample={a - base}:end_sample={e - base},asetpts=N/SR/TB"
        )
        out = tmpd / (f"part{k}.aac" if aac else f"part{k}.m4a")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lst),
            "-map",
            "0:a:0",
            "-af",
            trim,
            *plan.audio.args,
        ]
        if aac:
            keep_from = (cuts[k] - a) // frame
            drop = f"lt(n\\,{keep_from})"
            if k < n - 1:
                drop += f"+gte(n\\,{(cuts[k + 1] - a) // frame})"
            cmd += ["-bsf:a", f"noise=drop={drop}", "-f", "adts", str(out)]
        else:
            cmd += ["-f", "ipod", str(out)]
        started = time.monotonic()
        rc, _, last_msgs = run_ffmpeg(cmd, echo=False, procs=mine)
        if rc != 0:
            die(f"part {k + 1}: {ffmpeg_failure(rc, last_msgs)}")
        if aac and k < n - 1 and adts_frames(out) != (cuts[k + 1] - cuts[k]) // frame:
            die(
                f"part {k + 1} has {adts_frames(out)} AAC frames, expected "
                f"{(cuts[k + 1] - cuts[k]) // frame}"
            )
        say(
            f"  part {k + 1}/{n} ({fmt_time((cuts[k + 1] - cuts[k]) / plan.audio.sample_rate)})"
            f" encoded in {fmt_span(time.monotonic() - started)}"
        )
        return out

    mine: set[subprocess.Popen[bytes]] = set()
    log = getattr(ROUTE, "log", None)

    def call(k: int) -> Path:
        ROUTE.log = log  # a parallel build's messages go to its own log
        return piece(k)

    pool = ThreadPoolExecutor(n)
    try:
        outs = list(pool.map(call, range(n)))
    except BaseException:
        with LIVE_LOCK:
            for proc in mine:
                proc.terminate()  # this book's other parts; not other books'
        raise
    finally:
        pool.shutdown(wait=True)
    # Joined ADTS keeps the raw AAC timebase (1/28224000); the muxer gives
    # the chapter track that timescale, and any chapter over ~76 s overflows
    # it. Put the timestamps in a 1/sample_rate timebase, as --audio copy does.
    setts = f"setts=time_base=1/{plan.audio.sample_rate}"
    if aac:
        joined = tmpd / "joined.aac"
        with joined.open("wb") as fh:
            for p in outs:
                with p.open("rb") as src:
                    shutil.copyfileobj(src, fh)
                p.unlink()
        # The last frame is padded out to 1024 samples. A one-piece encode
        # gives its last packet only the samples that are audio, and the MP4
        # edit list ends there; do the same, or the book gains the padding.
        frames = adts_frames(joined)
        extra = frames * frame - delay - total
        if not 0 <= extra < frame:
            die(f"the joined parts hold {frames} AAC frames, not {(total + delay) / frame:.1f}")
        if extra:
            last = f"DURATION*{frame - extra}/{frame}"
            setts += f":duration=if(eq(N\\,{frames - 1})\\,{last}\\,DURATION)"
        inputs = ["-itsoffset", f"{-delay / plan.audio.sample_rate:.9f}", "-i", str(joined)]
        return inputs, setts
    lst = tmpd / "parts.txt"
    lst.write_text(
        "ffconcat version 1.0\n" + "".join(f"file '{p}'\n" for p in outs), encoding="utf-8"
    )
    return ["-f", "concat", "-safe", "0", "-i", str(lst)], setts
