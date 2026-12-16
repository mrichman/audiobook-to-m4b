"""Checking a finished build before it replaces anything."""

import json
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import APPLE_PLAYABLE
from .metadata import read_mp4_extras
from .output import say
from .util import fmt_time, json_obj, pmap, run

if TYPE_CHECKING:
    from .plan import BookPlan


def stream_md5(inputs: list[str], codec_args: list[str]) -> str:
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


def verify_output(
    path: Path, plan: BookPlan, concat: Path, cover_used: bool, normalized: bool
) -> tuple[list[str], list[str], str | None]:
    """Problems that block the file, warnings, and a note on losslessness."""
    say("Checking the new file ...")
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ]
    )
    info = json.loads(out.stdout or "{}")
    streams = info.get("streams", [])
    errors: list[str] = []
    warnings: list[str] = []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not audio:
        return ["no audio stream in the output"], [], None
    codec = audio.get("codec_name")
    expected = plan.tracks[0].codec if plan.audio.mode == "copy" else plan.audio.mode
    if codec != expected:
        errors.append(f"audio is {codec}, expected {expected}")
    if codec not in APPLE_PLAYABLE:
        warnings.append(
            f"{codec} audio in an .m4b won't play in Apple Books or iOS players such as Absorb"
        )
    n_ch = len(info.get("chapters", []))
    if n_ch != len(plan.chapters):
        errors.append(f"{n_ch} chapters, expected {len(plan.chapters)}")
    if plan.chapters and not any(s.get("codec_type") == "data" for s in streams):
        errors.append(
            "the QuickTime chapter track is missing, so Apple/iOS players won't show chapters"
        )
    if cover_used and not any(json_obj(s, "disposition").get("attached_pic") for s in streams):
        errors.append("the cover is missing")
    dur = float(info.get("format", {}).get("duration") or 0)
    if abs(dur - plan.total) > max(2.0, plan.total * 0.001):
        errors.append(f"length is {fmt_time(dur)}, expected {fmt_time(plan.total)}")
    if plan.extra:
        got = read_mp4_extras(path)
        missing = [k for k in plan.extra if not k.startswith("sort_") and k not in got]
        if missing:
            errors.append(f"tags missing: {', '.join(missing)}")

    lossless = None
    src = ["-f", "concat", "-safe", "0", "-i", str(concat)]
    if plan.audio.mode == "copy":
        a, b = pmap(
            lambda io: stream_md5(*io), [(src, ["-c", "copy"]), (["-i", str(path)], ["-c", "copy"])]
        )
        if a and a == b:
            lossless = "audio packets identical to the source"
        else:
            errors.append("copied audio differs from the source")
    elif plan.audio.mode == "alac" and not normalized and plan.audio.pcm:
        conv = ["-ar", str(plan.audio.sample_rate), "-ac", str(plan.audio.channels)]
        a, b = pmap(
            lambda io: stream_md5(*io),
            [(src, [*conv, "-c:a", plan.audio.pcm]), (["-i", str(path)], ["-c:a", plan.audio.pcm])],
        )
        if a and a == b:
            lossless = "decoded audio identical to the decoded source (lossless)"
        else:
            errors.append("decoded audio differs from the decoded source")
    return errors, warnings, lossless
