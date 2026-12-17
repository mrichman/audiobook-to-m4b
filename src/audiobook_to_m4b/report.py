"""The quality report on a book's sources (--report)."""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import statistics
lazy import tempfile
lazy from concurrent.futures import ThreadPoolExecutor

from .audible_files import concat_option
from .output import say
from .util import BookError, fmt_time, image_size, pmap, run

if TYPE_CHECKING:
    from .discovery import Track
    from .plan import BookPlan


def damaged_frames(t: Track) -> list[tuple[float, int]]:
    """Where the decoder skipped frames: (time in file, frames missing)."""
    out = run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-select_streams",
            "a:0",
            "-show_entries",
            "frame=pts,duration",
            "-of",
            "csv=p=0",
            str(t.path),
        ]
    )
    found: list[tuple[float, int]] = []
    prev_end: int | None = None
    for line in out.stdout.splitlines():
        parts = line.split(",")
        if len(parts) < 2 or not parts[0].lstrip("-").isdigit() or not parts[1].isdigit():
            continue
        pts, dur = int(parts[0]), int(parts[1])
        if prev_end is not None and dur and pts - prev_end >= dur // 2:
            found.append((float(prev_end * t.time_base), max(1, round((pts - prev_end) / dur))))
        prev_end = pts + dur
    return found


def edge_levels(t: Track) -> tuple[float, float]:
    """Mean volume (dB) of the first and last 0.3 s of a file."""

    def level(pre: list[str]) -> float:
        out = run(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostats",
                *pre,
                "-i",
                str(t.path),
                "-map",
                "0:a:0",
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ]
        )
        m = re.search(r"mean_volume: (-?[\d.]+|-inf) dB", out.stderr)
        return float(m.group(1)) if m and m.group(1) != "-inf" else -120.0

    return level(["-t", "0.3"]), level(["-sseof", "-0.3"])


def measure_loudness(concat: Path, target: float = -18.0) -> dict[str, Any]:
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
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", out.stderr, re.DOTALL)
    if not m:
        raise BookError("couldn't measure loudness")
    return json.loads(m.group(0))


def write_concat(tracks: list[Track], durations: list[float], path: Path) -> Path:
    with path.open("w", encoding="utf-8") as fh:
        fh.write("ffconcat version 1.0\n")
        for tr, dur in zip(tracks, durations):
            p = str(tr.path).replace("'", r"'\''")
            fh.write(f"file '{p}'\n")
            fh.write(concat_option(tr.path))
            # Place each file exactly where the previous one ends, rather than
            # where its (possibly estimated) header says it ends.
            fh.write(f"duration {dur:.6f}\n")
    return path


def quality_report(plan: BookPlan) -> list[str]:
    say("Checking the source audio for the quality report ...")
    lines: list[str] = []
    tracks = plan.tracks
    with tempfile.TemporaryDirectory(prefix="m4b-report-") as tmp, ThreadPoolExecutor(3) as pool:
        loud_f = pool.submit(
            measure_loudness, write_concat(tracks, plan.concat_durations, Path(tmp) / "list.txt")
        )
        damage_f = pool.submit(pmap, damaged_frames, tracks)
        edges_f = pool.submit(pmap, edge_levels, tracks)
        damage, edges = damage_f.result(), edges_f.result()
        try:
            loud = loud_f.result()
        except BookError:
            loud = None

    total_bad = sum(n for d in damage for _, n in d)
    if total_bad:
        frame_ms = 1152 * 1000 / (tracks[0].sample_rate or 44100)
        lines.append(
            f"{total_bad} damaged frame(s), ~{total_bad * frame_ms / 1000:.1f} s "
            "in all; the decoder skips them:"
        )
        for t, d in zip(tracks, damage):
            if d:
                spots: list[str] = []
                for s, _ in d:
                    if fmt_time(s) not in spots:
                        spots.append(fmt_time(s))
                at = ", ".join(spots[:8]) + (" ..." if len(spots) > 8 else "")
                lines.append(f"  {t.path.name}: {sum(n for _, n in d)} at {at}")
    else:
        lines.append("no damaged frames")
    abrupt: list[str] = []
    for i, (t, (head, tail)) in enumerate(zip(tracks, edges)):
        if tail > -40 and i + 1 < len(tracks):
            abrupt.append(
                f"  {t.path.name} ends mid-speech ({tail:.0f} dB in the last 0.3 s)"
                + (
                    "; the next file starts mid-speech too, so audio may be missing between them"
                    if edges[i + 1][0] > -40
                    else ""
                )
            )
        if head > -40 and i == 0:
            abrupt.append(f"  {t.path.name} starts mid-speech")
    lines += (
        ["files that may be cut off:", *abrupt]
        if abrupt
        else ["every file starts and ends at a pause"]
    )
    if loud:
        lines.append(
            f"loudness {float(loud['input_i']):.1f} LUFS integrated, peaks "
            f"{float(loud['input_tp']):.1f} dBTP"
            + ("; quiet: consider --normalize" if float(loud["input_i"]) < -23 else "")
        )
    if (
        plan.lookup
        and plan.lookup.edition
        and (rt := plan.lookup.edition.get("runtime_length_min"))
    ):
        diff = plan.total / 60 - rt
        lines.append(
            f"runtime {plan.total / 60:.0f} min vs Audible's {rt} min "
            f"({diff:+.0f} min)"
            + ("; check for missing audio" if abs(diff) > max(3, 0.02 * rt) else "")
        )
    if plan.words and len(plan.words) == len(plan.chapters) > 3:
        lengths = [(e - s) / 60 for s, e, _ in plan.chapters]
        wpm = [w / ln for w, ln in zip(plan.words, lengths) if ln > 0]
        mean, sd = statistics.mean(wpm), statistics.stdev(wpm)
        odd = [(i + 1, r) for i, r in enumerate(wpm) if sd and abs(r - mean) > 2.5 * sd]
        lines.append(f"narration pace {mean:.0f} words/min on average")
        for n, r in odd:
            lines.append(
                f"  chapter {n} runs at {r:.0f} words/min: "
                + (
                    "audio may be missing or cut"
                    if r > mean
                    else "audio may be repeated or include extra material"
                )
            )
    if plan.cover and not plan.cover_url and (size := image_size(plan.cover)) and max(size) < 1000:
        lines.append(
            f"cover is {size[0]}x{size[1]}"
            + (
                "; --cover-source online gets Audible's 2400 px version"
                if plan.lookup and plan.lookup.edition
                else ""
            )
        )
    return lines
