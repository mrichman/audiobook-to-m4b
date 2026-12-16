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

2. Push more to Audiobookshelf after a scan: narrator, publisher, series,
   description and ASIN (--fill already sends covers and authors). It keeps
   the details it stored (it shows no publisher for books written here), and
   a book moved by --organize loses any edits made in Audiobookshelf, which
   could be copied from the old entry to the new one.

3. Edit an existing .m4b's chapters.
   Fixing one misheard or wrong title today means rebuilding the book.
   Plan: --chapters-out FILE writes "0:12:34 Title" lines; --chapters-in
   FILE applies them with rewrite_mp4() (as --fill does: audio copied and
   checked unchanged).

4. Merge books split across files in one folder ("Revelation Space, Part
   1/2.m4b"); split folders are already merged by --audit --fix all.

5. Remember per-folder durations and silence results in STATE_DIR so a dry
   run followed by a real run doesn't decode twice.

6. Faster transcription on Apple Silicon (mlx-whisper or whisper.cpp) instead
   of CPU-only openai-whisper, which took ~8 min for Tarzan's 28 chapter
   openings; that would make small.en, which mishears less, the default.

7. Correct misheard narration titles against the book's text when one is
   available ("The White Aip" -> "The White Ape").

8. Metadata and chapter titles for books Audible doesn't sell.
   --lookup only knows Audible, so public-domain and other recordings get
   nothing.
   Plan: LibriVox's API (a recording's sections, with titles, which pairs
   with the Gutenberg support) and Open Library (author, year, cover), used
   when Audible has no match.

9. Watch a downloads folder for new audiobook folders: build, verify, copy
   to the library, scan, sync chapters, archive the sources, and notify
   (--notify). On the NAS a scheduled task running --batch --quiet every hour
   covers most of it, since finished and failed books are skipped.

10. Shell completion for the 68 options and their choices, generated from
    the argparse parser (shtab), installed by a --completion zsh|bash flag.
