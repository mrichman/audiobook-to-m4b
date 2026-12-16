# Backlog

Planned features, most useful first. Each item notes the evidence
from the library on the NAS (audit of 2026-12-11) and how to build it.

1. Check that a split book's parts are one edition before merging.
   Seen: Oathbringer [03] is an AAC .m4a among MP3 parts (likely the same
   GraphicAudio edition, but unverified).
   Plan: in find_splits(), compare narrator/artist, publisher, album (after
   PART_RE), sample rate and channels across parts; differences become a
   blocker unless --force, and are shown in the audit line.

2. Audible .aa/.aax input.
   Seen: Larry Niven/Ringworld holds only Ringworld_MP332_seetothepee.aa,
   invisible to this script and to Audiobookshelf.
   Plan: activation_bytes = "xxxxxxxx" in the config file; add .aa/.aax to
   AUDIO_EXTS only when it is set, pass -activation_bytes to ffprobe and
   ffmpeg for those files, and decode (they can't be copied into .m4b as
   is). Without the setting, report them in the audit as "needs activation
   bytes".

3. A deep damage scan: --audit --deep.
   The audit only notices files that won't open (High Functioning.m4b had
   no moov atom). Truncated or corrupt audio inside a file that opens
   is missed.
   Plan: decode each file (ffmpeg -v error -f null -), count decode errors
   and compare the decoded length with the header's. Slow (~100x real
   time), so remember results in STATE_DIR keyed by path, size and mtime,
   and run several at once like --jobs.

4. Machine-readable audit: --json.
   Plan: dump LibBook/Split data (folder, problems, groups, sizes, lengths)
   as JSON to stdout, so the library's state can be tracked over time or
   shown on a dashboard; the text report stays the default.

5. Push more than chapters to Audiobookshelf after a scan: narrator,
   publisher, series, description and ASIN. It keeps the details it stored
   (it shows no publisher for books written here), and a book moved by
   --organize loses any edits made in Audiobookshelf, which could be copied
   from the old entry to the new one.

6. Merge books split across files in one folder ("Revelation Space, Part
   1/2.m4b"); split folders are already merged by --audit --fix all.

7. Remember per-folder durations and silence results in STATE_DIR so a dry
   run followed by a real run doesn't decode twice.

8. Faster transcription on Apple Silicon (mlx-whisper or whisper.cpp) instead
   of CPU-only openai-whisper, which took ~8 min for Tarzan's 28 chapter
   openings; that would make small.en, which mishears less, the default.

9. Correct misheard narration titles against the book's text when one is
   available ("The White Aip" -> "The White Ape").

10. Watch a downloads folder for new audiobook folders: build, verify, copy
   to the library, scan, sync chapters, archive the sources, and notify
   (--notify). On the NAS a scheduled task running --batch every hour
   covers most of it, since finished and failed books are skipped.
