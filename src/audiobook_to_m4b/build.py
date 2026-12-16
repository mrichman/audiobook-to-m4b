"""Building a book: decode, encode, verify and put the file in place."""

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
lazy import math
lazy import tempfile
lazy from fractions import Fraction

from .archive import archive_sources, library_archive, move_into, remove_empty_dirs
from .encode import extract_cover, ffmpeg_failure, mp4_cover, run_ffmpeg
from .fs import builds_locally, copy_over
from .metadata import write_extra_atoms
from .net import http_get
from .parts import encode_in_parts, encode_parts
from .report import measure_loudness, write_concat
from .util import (
    BookError,
    die,
    ffmeta_escape,
    fmt_time,
    note,
    pmap,
    run,
    split_long_chapters,
    warn,
)
from .verify import verify_output

if TYPE_CHECKING:
    from .discovery import Track
    from .plan import BookPlan


def decode_each(plan: BookPlan, tmpd: Path) -> tuple[Path, int, list[tuple[Path, int]]]:
    """Decode every input on its own to FLAC; return a concat list of them.

    Joining the inputs first would push them through one decoder that's never
    reset between files: MP3 and WMA blend the start of each file with the end
    of the one before, and WMA adds two extra frames at every boundary. FLAC
    frames stand alone, so joining the decoded files changes nothing.
    Returns the list, the number of damaged frames the decoder skipped, and
    each decoded file with its length in samples.
    """
    fmt = "s16" if plan.audio.pcm in (None, "pcm_s16le") else "s32"
    # Every decoded file gets the book's sample rate and channel layout.
    # Inputs that differ (common in sets of MP3s) would otherwise change the
    # format mid-stream: FFmpeg then rebuilds the filter graph, asetpts=N/SR/TB
    # counts from zero again, and the encoder drops the audio that seems to
    # go back in time, leaving the book short.
    conform = []
    if plan.audio.sample_rate:
        layout = {1: "mono", 2: "stereo"}.get(plan.audio.channels)
        conform = [
            f"aformat=sample_rates={plan.audio.sample_rate}"
            + (f":channel_layouts={layout}" if layout else "")
        ]
    print(f"Decoding {len(plan.tracks)} file(s) ...", file=sys.stderr)

    def one(it: tuple[int, Track]) -> tuple[Path, Fraction, int, int]:
        i, t = it
        out = tmpd / f"{i:04d}.flac"
        # Equal blocks: FFmpeg 8's FLAC encoder takes the stream's block size
        # from the first frame it gets, and an AAC file whose first frame
        # decodes short (47 samples after the priming is cut) then gave a
        # FLAC whose every later frame "doesn't fit", and the whole file
        # dropped out of the book.
        r = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(t.path),
                "-map",
                "0:a:0",
                "-af",
                ",".join([*conform, "asetnsamples=n=4608:p=0"]),
                "-c:a",
                "flac",
                "-sample_fmt",
                fmt,
                "-compression_level",
                "0",
                str(out),
            ],
            check=False,
            capture_output=True,
        )
        if r.returncode != 0 or not out.exists():
            die(f"couldn't decode {t.path.name}: {r.stderr.decode(errors='replace')[-300:]}")
        # Read the start back: a FLAC this FFmpeg can't read would otherwise
        # only show up as a short book after the whole encode.
        back = run(["ffmpeg", "-v", "error", "-t", "30", "-i", str(out), "-f", "null", "-"])
        if back.returncode != 0 or back.stderr.strip():
            err = back.stderr.strip()
            why = err.splitlines()[0] if err else f"status {back.returncode}"
            die(
                f"the decoded copy of {t.path.name} can't be read back, so it would drop "
                f"out of the book: {why}"
            )
        q = run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=duration_ts,sample_rate",
                "-of",
                "csv=p=0",
                str(out),
            ]
        ).stdout
        rate, samples = (int(x) for x in q.strip().split(",")[:2])
        return out, Fraction(samples, rate), r.stderr.count(b"Header missing"), samples

    done = pmap(one, list(enumerate(plan.tracks)))
    lst = tmpd / "decoded.txt"
    with lst.open("w", encoding="utf-8") as fh:
        fh.write("ffconcat version 1.0\n")
        for path, dur, _, _ in done:
            fh.write(f"file '{path}'\nduration {math.ceil(dur * 1_000_000) / 1e6:.6f}\n")
    return lst, sum(d for _, _, d, _ in done), [(p, n) for p, _, _, n in done]


def build_book(plan: BookPlan, args) -> Path:
    output = plan.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="m4b-") as tmp:
        tmpd = Path(tmp)
        decode_damage = 0
        decoded: list[tuple[Path, int]] = []
        if plan.audio.mode == "copy":
            concat = write_concat(plan.tracks, plan.concat_durations, tmpd / "list.txt")
        else:
            concat, decode_damage, decoded = decode_each(plan, tmpd)
        plan.chapters = split_long_chapters(
            plan.chapters, plan.audio.sample_rate or plan.tracks[0].sample_rate or 44100
        )
        ffmeta = tmpd / "meta.txt"
        with ffmeta.open("w", encoding="utf-8") as fh:
            fh.write(";FFMETADATA1\n")
            for k, v in plan.meta.items():
                fh.write(f"{k}={ffmeta_escape(v)}\n")
            for start, end, name in plan.chapters:
                fh.write(
                    f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(start * 1000)}\n"
                    f"END={round(end * 1000)}\ntitle={ffmeta_escape(name)}\n"
                )

        cover = plan.cover
        if plan.cover_url:
            cover = tmpd / "cover.jpg"
            try:
                cover.write_bytes(http_get(plan.cover_url, timeout=60))
            except OSError as e:
                warn(f"couldn't download the cover ({e})")
                cover = None
        if plan.cover_track:
            cover = extract_cover(plan.cover_track, tmpd)
        if cover:
            cover = mp4_cover(cover, tmpd)

        filters: list[str] = []
        if args.normalize is not None:
            print("Measuring loudness ...", file=sys.stderr)
            m = measure_loudness(concat, args.normalize)
            filters.append(
                f"loudnorm=I={args.normalize}:TP=-1.5:LRA=11:measured_I={m['input_i']}:"
                f"measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
                f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
                "linear=true"
            )
            print(f"  {float(m['input_i']):.1f} LUFS -> {args.normalize:g} LUFS", file=sys.stderr)

        if plan.audio.mode != "copy":
            # Number the samples from zero. Otherwise an MP3 whose decoder
            # trims priming starts the stream at 0.026-0.05 s, and the muxer's
            # edit list then hides that much audio at the very end.
            filters.append("asetpts=N/SR/TB")
        audio_filter = ["-af", ",".join(filters)] if filters else []

        # Write under a temporary name, then rename, so a failed run never
        # leaves a half-written file under the final name (or loses an input
        # that is being converted in place). When the destination is on
        # another disk (a network share mounted on a Mac), build on the local
        # disk and copy the checked result over: a long write over the
        # network is slower and more likely to break than one copy.
        beside = output.with_name(f".{output.stem}.partial{output.suffix}")
        partial = tmpd / beside.name if builds_locally(output) else beside
        # A long book is encoded in pieces on several cores, then joined.
        audio_in = ["-f", "concat", "-safe", "0", "-i", str(concat)]
        audio_args = [*audio_filter, *plan.audio.args]
        parts = encode_parts(plan, args, decoded)
        if parts > 1:
            try:
                audio_in = encode_in_parts(plan, decoded, parts, tmpd)
                # Joined ADTS keeps the raw AAC timebase (1/28224000); the
                # muxer gives the chapter track that timescale, and any
                # chapter over ~76 s overflows it. Put the timestamps in a
                # 1/sample_rate timebase, as --audio copy does.
                audio_args = [
                    "-c:a",
                    "copy",
                    "-bsf:a",
                    f"setts=time_base=1/{plan.audio.sample_rate}",
                ]
            except BookError as e:
                warn(f"encoding in parts didn't work out ({e}); encoding in one piece")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-stats",
            "-y",
            *audio_in,
            "-f",
            "ffmetadata",
            "-i",
            str(ffmeta),
        ]
        if cover:
            cmd += ["-i", str(cover)]
        cmd += ["-map", "0:a:0"]
        if cover:
            cmd += ["-map", "2:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
        cmd += [
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            *audio_args,
            "-movflags",
            "+faststart",
            "-f",
            plan.audio.muxer,
            str(partial),
        ]

        verb = (
            "Copying"
            if plan.audio.mode == "copy"
            else "Joining the parts"
            if audio_args[:2] == ["-c:a", "copy"]
            else "Encoding"
        )
        print(f"{verb} (total {fmt_time(plan.total)}) ...", file=sys.stderr)
        if partial != beside:
            print(
                f"  building on this computer's disk, then copying to {output.parent}",
                file=sys.stderr,
            )
        try:
            return finish_build(plan, args, cmd, partial, cover, concat, decode_damage)
        except BaseException:
            partial.unlink(missing_ok=True)  # interrupted or failed: no leftovers
            beside.unlink(missing_ok=True)
            raise


def finish_build(
    plan: BookPlan,
    args,
    cmd: list[str],
    partial: Path,
    cover: Path | None,
    concat: Path,
    decode_damage: int,
) -> Path:
    """Run the encode, check the result and put it in place."""
    output = plan.output
    rc, damaged, last = run_ffmpeg(cmd)
    damaged += decode_damage
    if damaged:
        ms = damaged * 1152 * 1000 // (plan.tracks[0].sample_rate or 44100)
        note(
            f"the decoder skipped {damaged} damaged MP3 frame(s) in the source files "
            f"(~{ms} ms of audio); players skip them too."
        )
    if rc != 0:
        partial.unlink(missing_ok=True)
        die(ffmpeg_failure(rc, last))
    if plan.extra:
        try:
            write_extra_atoms(partial, plan.extra)
        except Exception as e:  # noqa: BLE001 - keep the audio even if tagging fails
            warn(f"couldn't write extra tags ({e})")

    if args.verify:
        errors, warnings, lossless = verify_output(
            partial, plan, concat, cover is not None, args.normalize is not None
        )
        for w in warnings:
            warn(w)
        if errors:
            partial.unlink(missing_ok=True)
            die(
                "the new file failed its checks, so nothing was replaced:\n  " + "\n  ".join(errors)
            )
        print(f"  checks passed{f'; {lossless}' if lossless else ''}", file=sys.stderr)

    if partial.parent != output.parent:  # built on the local disk
        partial = copy_over(partial, output)

    if args.archive_sources:
        if not args.verify:
            warn("not archiving the sources: that needs the checks (drop --no-verify)")
        else:
            dest = archive_sources(plan, args)
            print(f"  moved the source files to {dest}", file=sys.stderr)
    old = [p for p in plan.replaces if p.exists()]
    if old:
        dest = plan.archive_dir or library_archive(output.parent)
        move_into(old, dest, output.parent)
        remove_empty_dirs(output.parent)
        print(f"  moved the copy it replaces to {dest}", file=sys.stderr)
    partial.replace(output)

    info = json.loads(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_chapters",
                "-show_streams",
                str(output),
            ]
        ).stdout
    )
    codec = next(
        (s.get("codec_name") for s in info.get("streams", []) if s.get("codec_type") == "audio"),
        "?",
    )
    print(f"\nWrote {output}")
    print(
        f"  {fmt_time(float(info['format']['duration']))}, {len(info.get('chapters', []))} "
        f"chapters, {output.stat().st_size / 1e6:.1f} MB, audio: {codec}"
    )
    return output
