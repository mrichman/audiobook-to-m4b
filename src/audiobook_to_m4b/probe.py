"""A quick ffprobe of a finished or library file."""

import json
import re
from pathlib import Path

from .discovery import is_video, picture_stream
from .util import first, run, tags_of

DAMAGED_RE = re.compile(
    r"(?i)moov atom not found|invalid data found|truncat|"
    r"end of file|header missing|could not find codec parameters"
)


def audit_probe(path: Path) -> dict:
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
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    pic = picture_stream(streams)
    tags = tags_of(info)
    return {
        "codec": audio.get("codec_name"),
        "duration": float((info.get("format") or {}).get("duration") or 0),
        "chapters": len(info.get("chapters", [])),
        "title": first(tags, "title"),
        "album": first(tags, "album"),
        "artist": first(tags, "album_artist", "albumartist", "artist"),
        "artists": [
            v for k in ("album_artist", "albumartist", "artist", "author") if (v := tags.get(k))
        ],
        "narrator": first(tags, "narrator", "composer", "performer"),
        "publisher": first(tags, "publisher", "label"),
        "description": first(tags, "description", "synopsis", "comment"),
        "series": first(tags, "series", "mvnm", "movementname"),
        "series_part": first(tags, "series-part", "series_part", "mvin", "movement"),
        "cover": (int(pic.get("width") or 0), int(pic.get("height") or 0)) if pic else None,
        "rate": int(audio.get("sample_rate") or 0),
        "channels": int(audio.get("channels") or 0),
        "video": is_video(streams),
        "ok": out.returncode == 0,
        # The file is there but broken, e.g. a download cut short (no moov atom).
        "damaged": out.returncode != 0 and path.exists() and bool(DAMAGED_RE.search(out.stderr)),
        "error": (
            out.stderr.strip().splitlines()[-1].replace(f"{path}: ", "")
            if out.stderr.strip()
            else ""
        ),
    }
