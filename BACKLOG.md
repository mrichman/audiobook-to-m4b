# Backlog

Planned work, in the order to do it. Each item notes the evidence (from the
library on the NAS, audit of 2026-12-11, or from the code) and how to build it.

The order weighs what an item is worth against what it costs. Changes that
catch whole classes of bugs come first. Then features, most asked-for first.
Internal cleanups whose payoff is mostly for future changes come last.

1. Correct misheard narration titles against the book's text when one is
   available ("The White Aip" -> "The White Ape").

2. Watch a downloads folder for new audiobook folders: build, verify, copy
   to the library, scan, sync chapters, archive the sources, and notify
   (--notify). On the NAS a scheduled task running --batch --quiet every hour
   covers most of it, since finished and failed books are skipped, and a run
   that finds the last one still working on the same folders exits.

3. --json for --batch and --dry-run, not only --audit.
   A scheduled task or a dashboard could then read what was built, skipped
   and failed, and why, without parsing the text. Same `schema` number scheme
   as the audit's JSON.

4. --report on an existing .m4b.
   A quick health check of one finished book (damaged frames, cut-off audio,
   loudness, chapter pace, cover size) without auditing the whole library.

5. Warn when the config file holding abs_token can be read by others.
   Seen: the README's Docker example mounts the config into the container;
   nothing checks its mode. Plan: on load, if abs_token is set and the file
   is group- or world-readable, warn with the chmod 600 to run.

6. Test names in both Unicode forms.
   macOS can hand over decomposed (NFD) names where a Linux NAS stores
   composed (NFC) ones, so "Été" can be two different strings for one
   folder. Names are normalized for some comparisons (collections,
   Audiobookshelf paths, audit words) but not all. Plan: Hypothesis tests
   that matching Audiobookshelf paths, finding duplicates and split folders
   give the same answer for either form; normalize where they don't.

7. Split the largest functions.
   Seen: ruff's size limits (PLR0911-PLR0917: returns, branches, arguments,
   statements) are off in pyproject.toml because 37 places exceed them;
   plan_book, run_library and the interactive flows are the biggest.
   Plan: when a change touches one, pull its steps into named functions, and
   turn the limits on for each module as it passes.

8. Test interrupting parallel builds.
    Seen: jobs.py's loop for --jobs > 1 (lines 314-361), including its
    KeyboardInterrupt path, is untested; it's where a Ctrl-C could leave a
    stray ffmpeg or a partial file. Plan: a test with two slow fake jobs,
    interrupted, checking both stop and nothing is left behind.

9. More of FFmpeg behind media.py.
    Probing already is (tests describe files with fake_media). Silence
    detection, loudness and the post-build checks still call ffmpeg directly,
    so the logic that reads their output (chapter starts from silences, the
    verify step's decisions) can only be tested on real audio. Move each call
    into media.py with a parsed result, and test the parsing on canned ffmpeg
    output.

10. Keep the test audio between runs.
    Seen: the full suite takes 9 s (2026-12-17), and its slowest steps are
    fixtures that make audio with ffmpeg: test_dedupe.py's `originals` takes
    5.9 s, and being session-scoped it is made again by each xdist worker.
    Plan: keep what the fixtures make in pytest's cache
    (`config.cache.mkdir`), keyed on `ffmpeg -version` and the arguments, so
    only the first run makes it. Measure the suite before and after.

11. `just watch`: rerun the tests on each save.
    The tests that need no FFmpeg take 1.4 s, quick enough to run whenever a
    file changes. Plan: a recipe that runs `pytest -m "not ffmpeg"` under a
    file watcher (watchexec, or pytest-watcher as a dev dependency).

12. Mutation testing, now and then.
    Run mutmut on chapters.py, parts.py and verify.py to find code the tests
    run but don't check. Not in CI: it takes too long.

13. Decide which Python versions to support.
    It needs 3.15 (lazy imports, frozendict). That's fine for a command
    installed with `uv tool`, which fetches Python, but 3.13+ would let it run
    on a stock Debian or Ubuntu Python, at the cost of those features.
