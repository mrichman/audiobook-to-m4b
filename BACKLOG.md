# Backlog

Planned work, in the order to do it. Each item notes the evidence (from the
library on the NAS, audit of 2026-12-11, or from the code) and how to build it.

The order weighs what an item is worth against what it costs. Checks that
protect the first PyPI release come first, since a bad release can't be taken
back. Next come the changes that catch whole classes of bugs. Then features,
most asked-for first. Internal cleanups whose payoff is mostly for future
changes come last.

1. Smoke-test the built package before publishing it.
   Seen: the release workflow publishes the wheel that `uv build` made without
   ever installing it; a file left out of the wheel or a missing dependency
   would only show up for users.
   Plan: in release.yml's build job, after `uv build`, run
   `uvx --from dist/*.whl audiobook-to-m4b --version` and `--help`, list the
   wheel's files against the package's modules (check-wheel-contents), and run
   `uv lock --check`.

2. A typed Options object instead of argparse.Namespace.
   Seen: 33 functions take `args: Namespace`, so a misspelled option
   (`args.dry_rn`) or a wrong type is found only when that line runs; tests
   pass SimpleNamespace stand-ins that can drift from the real options.
   Plan: a frozen, slotted dataclass with a field per option (Literal types for
   choices such as audio and layout), built once in parse_args from argparse's
   result and the config file; a test checks the fields match the parser's
   options one for one.

3. Stricter type checking.
   After 2: basedpyright's "recommended" mode for src/, dropping the tests/
   exemptions in pyproject.toml (reportArgumentType and the Optional ones).
   Later, run Astral's ty next to it in CI.

4. Tests that measure themselves.
   Seen: line coverage is 78% and nothing stops it falling.
   Plan: branch coverage, and a `fail_under` in pyproject.toml set to the
   current figure and raised as it grows. Hypothesis property tests for the
   pure parsers: folder names ("Author - Title", series and part numbers),
   chapter-heading detection, part numbering, timestamps and the changelog.

5. Audible .aa/.aax input.
   Seen: Larry Niven/Ringworld holds only Ringworld_MP332_seetothepee.aa,
   invisible to audiobook-to-m4b and to Audiobookshelf.
   Plan: activation_bytes = "xxxxxxxx" in the config file; add .aa/.aax to
   AUDIO_EXTS only when it is set, pass -activation_bytes to ffprobe and
   ffmpeg for those files, and decode (they can't be copied into .m4b as
   is). Without the setting, report them in the audit as "needs activation
   bytes".

6. Edit an existing .m4b's chapters.
   Fixing one misheard or wrong title today means rebuilding the book.
   Plan: --chapters-out FILE writes "0:12:34 Title" lines; --chapters-in
   FILE applies them with rewrite_mp4() (as --fill does: audio copied and
   checked unchanged).

7. Push more to Audiobookshelf after a scan: narrator, publisher, series,
   description and ASIN (--fill already sends covers and authors). It keeps
   the details it stored (it shows no publisher for books written here), and
   a book moved by --organize loses any edits made in Audiobookshelf, which
   could be copied from the old entry to the new one.

8. Merge books split across files in one folder ("Revelation Space, Part
   1/2.m4b"); split folders are already merged by --audit --fix all.

9. Metadata and chapter titles for books Audible doesn't sell.
   --lookup only knows Audible, so public-domain and other recordings get
   nothing.
   Plan: LibriVox's API (a recording's sections, with titles, which pairs
   with the Gutenberg support) and Open Library (author, year, cover), used
   when Audible has no match.

10. Remember per-folder durations and silence results in STATE_DIR so a dry
    run followed by a real run doesn't decode twice.

11. Faster transcription on Apple Silicon (mlx-whisper or whisper.cpp) instead
    of CPU-only openai-whisper, which took ~8 min for Tarzan's 28 chapter
    openings; that would make small.en, which mishears less, the default.

12. Correct misheard narration titles against the book's text when one is
    available ("The White Aip" -> "The White Ape").

13. Watch a downloads folder for new audiobook folders: build, verify, copy
    to the library, scan, sync chapters, archive the sources, and notify
    (--notify). On the NAS a scheduled task running --batch --quiet every hour
    covers most of it, since finished and failed books are skipped.

14. Split the largest functions.
    Seen: ruff's size limits (PLR0911-PLR0917: returns, branches, arguments,
    statements) are off in pyproject.toml because 37 places exceed them;
    plan_book, run_library and the interactive flows are the biggest.
    Plan: when a change touches one, pull its steps into named functions, and
    turn the limits on for each module as it passes.

15. More of FFmpeg behind media.py.
    Probing already is (tests describe files with fake_media). Silence
    detection, loudness and the post-build checks still call ffmpeg directly,
    so the logic that reads their output (chapter starts from silences, the
    verify step's decisions) can only be tested on real audio. Move each call
    into media.py with a parsed result, and test the parsing on canned ffmpeg
    output.

16. Mutation testing, now and then.
    Run mutmut on chapters.py, parts.py and verify.py to find code the tests
    run but don't check. Not in CI: it takes too long.

17. Decide which Python versions to support.
    It needs 3.15 (lazy imports, frozendict). That's fine for a command
    installed with `uv tool`, which fetches Python, but 3.13+ would let it run
    on a stock Debian or Ubuntu Python, at the cost of those features.
