# Backlog

Planned work, in the order to do it. Each item notes the evidence (from the
library on the NAS, audit of 2026-12-11, or from the code) and how to build it.

The order weighs what an item is worth against what it costs. Changes that
catch whole classes of bugs come first. Then features, most asked-for first.
Internal cleanups whose payoff is mostly for future changes come last.

1. Audible .aa/.aax input.
   Seen: Larry Niven/Ringworld holds only Ringworld_MP332_seetothepee.aa,
   invisible to audiobook-to-m4b and to Audiobookshelf.
   Plan: activation_bytes = "xxxxxxxx" in the config file; add .aa/.aax to
   AUDIO_EXTS only when it is set, pass -activation_bytes to ffprobe and
   ffmpeg for those files, and decode (they can't be copied into .m4b as
   is). Without the setting, report them in the audit as "needs activation
   bytes".

2. Retry catalog lookups.
   Seen: only audiobookshelf.py retries. Audible, Audnexus, LibriVox and Open
   Library (net.http_get) get one try, so a 429 or 503 during a --batch builds
   that book with local metadata only (plan.py warns and goes on), and
   --batch then skips it as done; --chapters audible stops instead.
   Plan: retry in http_get with backoff on 429, 5xx and timeouts, honoring
   Retry-After, as audiobookshelf.py does; test it with a fake server.

3. Merge books split across files in one folder ("Revelation Space, Part
   1/2.m4b"); split folders are already merged by --audit --fix all.

4. Remember per-folder durations and silence results in STATE_DIR so a dry
   run followed by a real run doesn't decode twice.

5. Correct misheard narration titles against the book's text when one is
   available ("The White Aip" -> "The White Ape").

6. Watch a downloads folder for new audiobook folders: build, verify, copy
   to the library, scan, sync chapters, archive the sources, and notify
   (--notify). On the NAS a scheduled task running --batch --quiet every hour
   covers most of it, since finished and failed books are skipped, and a run
   that finds the last one still working on the same folders exits.

7. --json for --batch and --dry-run, not only --audit.
   A scheduled task or a dashboard could then read what was built, skipped
   and failed, and why, without parsing the text. Same `schema` number scheme
   as the audit's JSON.

8. --report on an existing .m4b.
   A quick health check of one finished book (damaged frames, cut-off audio,
   loudness, chapter pace, cover size) without auditing the whole library.

9. Warn when the config file holding abs_token can be read by others.
   Seen: the README's Docker example mounts the config into the container;
   nothing checks its mode. Plan: on load, if abs_token is set and the file
   is group- or world-readable, warn with the chmod 600 to run.

10. Merge the shared state files on save.
    Runs on different folders may now run at once, and failed.json,
    lookups.json and deep.json are each read at the start and written whole,
    so one run's save drops what the other added meanwhile. Nothing breaks
    (a failed book is retried, a lookup or decode is redone), but it's waste.
    Plan: under a short flock, read the file again and apply only this run's
    changes before writing.

11. Test names in both Unicode forms.
    macOS can hand over decomposed (NFD) names where a Linux NAS stores
    composed (NFC) ones, so "Été" can be two different strings for one
    folder. Names are normalized for some comparisons (collections,
    Audiobookshelf paths, audit words) but not all. Plan: Hypothesis tests
    that matching Audiobookshelf paths, finding duplicates and split folders
    give the same answer for either form; normalize where they don't.

12. Test the interactive flows.
    Seen: interactive.py is the largest module and 51% covered; the flows
    for a batch and a library check (lines 505-734) never run in tests.
    Plan: drive them with scripted answers and check the plan and the
    "equivalent command" each prints, so the questions and the options can't
    drift apart. Do it before splitting those functions (next item).

13. Split the largest functions.
    Seen: ruff's size limits (PLR0911-PLR0917: returns, branches, arguments,
    statements) are off in pyproject.toml because 37 places exceed them;
    plan_book, run_library and the interactive flows are the biggest.
    Plan: when a change touches one, pull its steps into named functions, and
    turn the limits on for each module as it passes.

14. Test interrupting parallel builds.
    Seen: jobs.py's loop for --jobs > 1 (lines 314-361), including its
    KeyboardInterrupt path, is untested; it's where a Ctrl-C could leave a
    stray ffmpeg or a partial file. Plan: a test with two slow fake jobs,
    interrupted, checking both stop and nothing is left behind.

15. More of FFmpeg behind media.py.
    Probing already is (tests describe files with fake_media). Silence
    detection, loudness and the post-build checks still call ffmpeg directly,
    so the logic that reads their output (chapter starts from silences, the
    verify step's decisions) can only be tested on real audio. Move each call
    into media.py with a parsed result, and test the parsing on canned ffmpeg
    output.

16. Make ty required in CI.
    It runs beside basedpyright but doesn't fail the build. Once it has gone a
    while without a false alarm, drop `continue-on-error` from its CI step and
    the `-` before it in the justfile's `typecheck` recipe.

17. Mutation testing, now and then.
    Run mutmut on chapters.py, parts.py and verify.py to find code the tests
    run but don't check. Not in CI: it takes too long.

18. Decide which Python versions to support.
    It needs 3.15 (lazy imports, frozendict). That's fine for a command
    installed with `uv tool`, which fetches Python, but 3.13+ would let it run
    on a stock Debian or Ubuntu Python, at the cost of those features.
