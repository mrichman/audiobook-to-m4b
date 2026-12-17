# Changelog

What changed in each release. Add to "Unreleased" as you go; `just release
X.Y.Z` turns it into that version's section, and the release workflow
publishes the section as the GitHub release notes.

## Unreleased

## 0.1.1 - 2026-12-17

The program is the same as in 0.1.0. Before each release, its tests now run
on an Apple Silicon Mac (macOS, with Homebrew's FFmpeg) as well as
on Linux, and the repository keeps that test machine's runner folder out of
git and out of Docker builds.

## 0.1.0 - 2026-12-17

The first release as a package: `uv tool install audiobook-to-m4b`, or the
image `ghcr.io/mrichman/audiobook-to-m4b` (linux/amd64 and linux/arm64, with
FFmpeg 9.1). The `whisper` tag adds Whisper, for `--chapter-titles narration`.
The package and images carry signed build attestations
(`gh attestation verify`).

### Added

- Runs on free-threaded Python 3.15t, without the GIL
  (`uv tool install --python 3.15t audiobook-to-m4b`), tested there in CI.
  `--version` says whether the Python it runs on is free-threaded and the
  GIL off.

- The audit reports chapter titles that name no chapter: every one the
  same ("Mastery (Unabridged)" 22 times) or the book's title and a number
  ("Influencer-001.mp3", "Titan (part 1 of 3)"), and `--fill` gives those
  books Audible's chapter list, as it does books without chapters. "Chapter
  1" to "Chapter N" isn't reported: that is often Audible's own list.

- `--audit --fix tags` takes notes such as "(Unabridged)" and "(62kbps)" out
  of `.m4b` and `.m4a` title, album and sort tags in place, without
  rebuilding (the audio isn't touched, and its length is checked after),
  and with `--abs-scan` out of the title Audiobookshelf stored. The old
  values are kept in `retitled.json` in the state folder. The audit reports
  such books ("title-notes").

- The audit finds books split across numbered files in one folder ("Dune,
  Part I.m4b" to "Part IV.m4b", "Title - 001.m4b" to "- 026.m4b"), and
  `--fix all` joins them into one `.m4b` named for the book, copying the
  audio as it is. Names must differ only in numbers counting 1 to N, so a
  series kept in one folder stays as it is; parts that look like copies, or
  hold different audio, are never joined, and parts whose tags disagree
  wait for `--force`. A book kept as one file per chapter ("Race and
  Culture - 01 - Preface", "- 02 - Ch. 1, A World View") is joined too
  when each name starts with the book's title.
- Audible's own files: `.aa` needs nothing extra, and `.aax` opens with the
  account's activation bytes (`activation_bytes` in the config file, or
  `--activation-bytes`), its AAC copied as it is. The audit reports both as
  playing only in Audible's app, and `--fix` converts them. `--debug` hides
  the key. Not yet tried on a real Audible file: tested with described files
  and with unencrypted AAC named `.aax` through FFmpeg 9.1.
- `--chapters-out FILE` writes an `.m4b`'s chapters as `0:12:34 Title` lines,
  and `--chapters-in FILE` puts edited ones back without touching the audio
  (checked unchanged); with `--abs-scan`, Audiobookshelf gets them too.
- `--lookup` turns to LibriVox and Open Library for a book Audible doesn't
  sell: the readers of a LibriVox recording of the same length, the full
  author, the year, the description and genre, and a cover if there's none.
  `--chapter-titles librivox[:ID]` takes chapter titles from a recording's
  sections, and `--chapter-titles gutenberg` finds the text LibriVox read.
- On Apple Silicon, mlx-whisper (`uv tool install mlx-whisper`) is used for
  transcription when it's installed, several times faster than OpenAI's
  Whisper on the CPU, and with the `small.en` model by default, which
  mishears less.
- `--abs-scan` also sets a new book's narrator, publisher, series and ASIN in
  Audiobookshelf (which reads no publisher or ASIN from an `.m4b`, and keeps
  what it stored for a book it knew), and its description where there's none;
  `--no-abs-sync-details` leaves them alone. A book `--organize` moves keeps
  what was edited in Audiobookshelf.
- `--completion bash|zsh|fish|tcsh|powershell` prints a shell completion
  script covering every option and its choices.
- A man page, `man/audiobook-to-m4b.1`, also attached to each release.
- `--version` also names the Python, FFmpeg and Whisper it would use, and
  where each one is.
- `--restore PATH` puts back what `--fix`, `--clean`, `--dedupe` and the rest
  moved to `_replaced/`, and `--purge-replaced DAYS` deletes what has been
  there longer than that. Moves into `_replaced/` are now logged in its
  `.moves.jsonl`.
- `--audit --deep` decodes every file to the end, finding audio that stops
  short or frames the decoder rejects; results are remembered between runs.
- `--json` prints the audit as JSON, with a `schema` number for its layout.
- `--quiet` prints only warnings, errors and what was done, and
  `--notify-on change|failure|always` says when `--notify` sends.
- `--debug` (or `AUDIOBOOK_TO_M4B_DEBUG=1`) shows each external command.
- A warning at startup when `--audio copy` runs with an FFmpeg older than 9.1,
  which can't keep MP3s as they are.
- Split books whose parts disagree on narrator, author, publisher, album or
  sample rate aren't joined without `--force`.
- A warning when the config file holds `abs_token` or `activation_bytes`
  and other users can read it, with the `chmod 600` that fixes it.

### Changed

- Books that `--audit --fix` rebuilds or merges get a clean title: no
  "(Unabridged)" or bit rate ("(62kbps)"). `--clean-title` drops bit rates
  too, and the stray ";" of titles tagged "Dune:; House Atreides", but now
  keeps "(Abridged)", which says what the recording is.

- What reading a whole file finds (its packets' lengths, and its silences
  when chapters come from them) is remembered in the state folder, so a
  `--dry-run` followed by the real run, or a book tried again, reads the
  audio once. A file that changed since is read again.

- Lookups at Audible, Audnexus, LibriVox, Open Library and Project
  Gutenberg, and cover downloads, are tried again when the server is busy
  (429, 5xx) or the connection fails: after 2, 6 and 18 seconds, or the
  server's Retry-After. A `--batch` no longer builds a book with local
  metadata only, and then skips it, because of one busy answer. A server
  that fails every try gets one try a request for the next ten minutes, so
  a catalog that's down doesn't stall a batch.
- One run at a time works on a folder: a run that would change files where
  another is working (the same folder, or one inside or above it) exits with
  the new status 75 and changes nothing (with `--quiet`, silently and with
  status 0, which a NAS's task scheduler won't report as a failure), so a
  scheduled `--batch` that starts before the last one ends leaves it be. Dry
  runs and a plain `--audit` aren't held back.
- A folder that doesn't exist exits with status 2 (bad usage) rather than 1;
  the README lists the exit codes.
- `--notify` sends only after runs in which a book was written or failed
  (`--notify-on always` for the old behavior).
- Values in the config file are checked like options on the command line: a
  wrong one is an error instead of being used as it is.

### Fixed

- `--audit` no longer spends minutes of a NAS's time before its first
  result on a large library: finding book folders inside other book folders
  compared every pair of folders (2.9 million pairs for 1,700 books), and now
  looks up each folder's parents. On a Mac, 10.6 s for 1,700 books became a
  few milliseconds.

- Names with accents now match whatever way they're spelled. "Brontë"
  was compared as "bront", so it never matched "Bronte"; titles such as
  "Été" or "Ñandú" counted as nothing at all, and so never matched; and a
  name copied from a Mac (decomposed, NFD) didn't match the same name stored
  on Linux (composed, NFC). This affected finding duplicates, split books,
  catalog lookups and organizing. Letters such as ø and ł, and other
  alphabets, now count too, and two author folders whose names differ only
  in Unicode form are one author.

- Audible's chapter breaks no longer collapse onto one pause. A part
  heading Audible lists for 3 seconds ("V. Awaken the Dimensional Mind") and
  the chapter after it both moved to the nearest pause, leaving a chapter 0
  seconds long; a break near the start could be pulled back onto "Opening
  Credits". Each break now moves at most halfway toward its neighbours.
  This applies to `--fill` and `--chapters audible`.

- A book in several files whose split cut a chapter in two (the first
  file ending in "Part 13", the next beginning with the rest of it) got that
  chapter twice. Now it's one, where the title is unique on both sides.

- The audit's space estimate for `--fix` priced every book as ALAC, and its
  summary said each would become ALAC; a book whose AAC or ALAC parts match
  is copied as it is, so it now counts at its own size.
- Two runs at once dropped each other's entries in the record of failed
  books, the Audible lookup cache and the `--deep` results: each read the
  file when it started and wrote all of it back. Each now adds and removes
  only its own entries, under a lock the other waits for.
- `--help` said `(default: True)` for `--no-verify` and the other off
  switches, as if they were on, and named some defaults twice.
- A chapter heading read as "Chapter Twenty. One Last Chance" was taken for
  chapter 21, "Last Chance".
- A title that leads with a series named in another alphabet ("Été [01]
  ...") wasn't split into title and series.
- Parts of a book in a series folder (`Author/Series/Title CD1`) were merged
  into the series folder itself.
- `--dedupe --abs-scan` stopped with an error when a removed copy had
  listening progress.
- `--fix all` converted loose files where they lay, naming the new `.m4b`
  after the author or library folder; they're now left for `--organize`.
- A book encoded in parts as AAC came out slightly longer than its source.
- Output from FFmpeg that isn't valid UTF-8 (a file name mangled by a network
  share) no longer stops a run.
