"""A quick ffprobe of a finished or library file."""

import re
from pathlib import Path
from typing import Any

from .discovery import is_video, picture_stream
from .media import probe_file
from .util import first, json_obj, tags_of

DAMAGED_RE = re.compile(
    r"(?i)moov atom not found|invalid data found|truncat|"
    r"end of file|header missing|could not find codec parameters"
)


def audit_probe(path: Path) -> dict[str, Any]:
    pr = probe_file(path, errors_only=True)
    info = pr.info
    streams = info.get("streams", [])
    audio: dict[str, Any] = next((s for s in streams if s.get("codec_type") == "audio"), None) or {}
    pic = picture_stream(streams)
    tags = tags_of(info)
    return {
        "codec": audio.get("codec_name"),
        "duration": float(json_obj(info, "format").get("duration") or 0),
        "chapters": len(info.get("chapters", [])),
        "chapter_titles": [
            str(json_obj(c, "tags").get("title") or "") for c in info.get("chapters", [])
        ],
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
        "ok": pr.ok,
        # The file is there but broken, e.g. a download cut short (no moov atom).
        "damaged": not pr.ok and path.exists() and bool(DAMAGED_RE.search(pr.stderr)),
        "error": (
            pr.stderr.strip().splitlines()[-1].replace(f"{path}: ", "") if pr.stderr.strip() else ""
        ),
    }
