"""File types, codecs and other fixed values."""

import os
import re
from pathlib import Path

AUDIO_EXTS = frozenset(
    {
        ".mp3",
        ".m4a",
        ".m4b",
        ".aac",
        ".mp4",
        ".flac",
        ".ogg",
        ".oga",
        ".opus",
        ".wav",
        ".wma",
        ".aif",
        ".aiff",
        ".aa",  # Audible's own formats (audible_files.py)
        ".aax",
    }
)
MP4_EXTS = frozenset({".m4a", ".m4b", ".mp4"})
IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png"})
COVER_NAMES = ("cover", "folder", "front", "album", "art", "artwork")
# Codecs that can be copied into an .m4b unchanged, and the muxer to use.
# The ipod muxer is the most compatible but refuses MP3; mp4 accepts it.
# The type checker can't call 3.15's frozendict yet (pyright ignore below).
COPY_MUXER = frozendict({"aac": "ipod", "alac": "ipod", "mp3": "mp4"})  # pyright: ignore[reportCallIssue]
# Codecs Apple's audio framework (Apple Books, iOS players) can play from MP4.
APPLE_PLAYABLE = frozenset({"aac", "alac"})
# What the audit accepts inside an .m4b: Apple devices also decode Dolby
# Digital (Plus), which full-cast and Atmos editions use. Not written here.
APPLE_DECODES = APPLE_PLAYABLE | {"ac3", "eac3"}
LOSSLESS_CODECS = frozenset({"alac", "flac", "wavpack", "ape", "tta", "mlp", "truehd"})
# ffprobe/ffmpeg are process-bound; run several at once.
PROBE_WORKERS = min(16, os.process_cpu_count() or 4)
USER_AGENT = "audiobook-to-m4b"
CONFIG_PATH = Path("~/.config/audiobook-to-m4b.toml")
DEFAULT_ARCHIVE = "~/Audiobook Sources"
STATE_DIR = Path("~/.local/state/audiobook-to-m4b")  # failure record, build logs
# Inside a library, replaced files go here (same share, so moving is instant).
# Audiobookshelf skips any folder holding a file named .ignore.
LIBRARY_ARCHIVE = "_replaced"
# Folders Audiobookshelf reads as discs of the book in the folder above.
DISC_RE = re.compile(r"(?i)^(?:cd|dis[ck])[\s_-]*\d+$")
# One part of a book whose other parts sit in sibling folders: "Title CD1",
# "Title Disc 2", "Title [03]", "Title (2 of 5)", "part 4". Audiobookshelf
# reads each such folder as a book of its own. A bare "Volume 9" or "#38" is
# not a part: anthologies and magazine issues are numbered that way.
PART_RE = re.compile(
    r"(?i)^(?P<base>.*?)[\s_.,-]*(?:(?:cd|dis[ck]|part|pt\.?)[\s_.-]*(?P<n1>\d{1,3})"
    r"|\[(?P<n2>\d{1,3})\]"
    r"|\(\s*(?:(?:cd|dis[ck]|part|pt\.?)[\s_.-]*)?(?P<n3>\d{1,3})\s+of\s+\d{1,3}\s*\))$"
)
SKIP_DIRS = frozenset({"#recycle", "@eaDir", "#snapshot", LIBRARY_ARCHIVE})
FREEFORM = "----:com.apple.iTunes:"
MIN_CHAPTER = 10.0  # seconds; closer chapter breaks are merged
# Video codecs: an .mp4 with one of these (not flagged as an attached
# picture) is a video, not an audiobook with cover art.
VIDEO_CODECS = frozenset(
    {"h264", "hevc", "mpeg4", "mpeg2video", "vp8", "vp9", "av1", "msmpeg4v3", "wmv3"}
)
