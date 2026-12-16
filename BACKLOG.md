# Backlog

Planned work, most useful first. Each item notes the evidence (from the
library on the NAS, audit of 2026-12-11, or from the code) and how to build it.

1. Audible .aa/.aax input.
   Seen: Larry Niven/Ringworld holds only Ringworld_MP332_seetothepee.aa,
   invisible to audiobook-to-m4b and to Audiobookshelf.
   Plan: activation_bytes = "xxxxxxxx" in the config file; add .aa/.aax to
   AUDIO_EXTS only when it is set, pass -activation_bytes to ffprobe and
   ffmpeg for those files, and decode (they can't be copied into .m4b as
   is). Without the setting, report them in the audit as "needs activation
   bytes".

2. A deep damage scan: --audit --deep.
   The audit only notices files that won't open (High Functioning.m4b had
   no moov atom). Truncated or corrupt audio inside a file that opens
   is missed.
   Plan: decode each file (ffmpeg -v error -f null -), count decode errors
   and compare the decoded length with the header's. Slow (~100x real
   time), so remember results in STATE_DIR keyed by path, size and mtime,
   and run several at once like --jobs.

3. Machine-readable audit: --json.
   Plan: dump LibBook/Split data (folder, problems, groups, sizes, lengths)
   as JSON to stdout, so the library's state can be tracked over time or
   shown on a dashboard; the text report stays the default.

4. Push more to Audiobookshelf after a scan: narrator, publisher, series,
   description and ASIN (--fill already sends covers and authors). It keeps
   the details it stored (it shows no publisher for books written here), and
   a book moved by --organize loses any edits made in Audiobookshelf, which
   could be copied from the old entry to the new one.

5. Edit an existing .m4b's chapters.
   Fixing one misheard or wrong title today means rebuilding the book.
   Plan: --chapters-out FILE writes "0:12:34 Title" lines; --chapters-in
   FILE applies them with rewrite_mp4() (as --fill does: audio copied and
   checked unchanged).

6. Merge books split across files in one folder ("Revelation Space, Part
   1/2.m4b"); split folders are already merged by --audit --fix all.

7. Remember per-folder durations and silence results in STATE_DIR so a dry
   run followed by a real run doesn't decode twice.

8. Faster transcription on Apple Silicon (mlx-whisper or whisper.cpp) instead
   of CPU-only openai-whisper, which took ~8 min for Tarzan's 28 chapter
   openings; that would make small.en, which mishears less, the default.

9. Correct misheard narration titles against the book's text when one is
   available ("The White Aip" -> "The White Ape").

10. Metadata and chapter titles for books Audible doesn't sell.
    --lookup only knows Audible, so public-domain and other recordings get
    nothing.
    Plan: LibriVox's API (a recording's sections, with titles, which pairs
    with the Gutenberg support) and Open Library (author, year, cover), used
    when Audible has no match.

11. Watch a downloads folder for new audiobook folders: build, verify, copy
    to the library, scan, sync chapters, archive the sources, and notify
    (--notify). On the NAS a scheduled task running --batch --quiet every hour
    covers most of it, since finished and failed books are skipped.

12. Shell completion for the 66 options and their choices, generated from
    the argparse parser (shtab), installed by a --completion zsh|bash flag.

13. Run the tests on macOS too, weekly or on release tags.
    CI tests on Linux only (in the Docker image); macOS code paths such as
    reading `mount` in fs.py and the aac_at encoder aren't exercised there.
