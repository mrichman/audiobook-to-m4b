# Changelog

What changed in each release. Add to "Unreleased" as you go; `just release
X.Y.Z` turns it into that version's section, and the release workflow
publishes the section as the GitHub release notes.

## Unreleased

The first release as a package: `uv tool install audiobook-to-m4b`, or the
image `ghcr.io/mrichman/audiobook-to-m4b` (linux/amd64 and linux/arm64, with
FFmpeg 9.1). The `whisper` tag adds Whisper, for `--chapter-titles narration`.
The package and images carry signed build attestations
(`gh attestation verify`).

### Added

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

### Changed

- Lookups at Audible, Audnexus, LibriVox, Open Library and Project
  Gutenberg, and cover downloads, are tried again when the server is busy
  (429, 5xx) or the connection fails: after 2, 6 and 18 seconds, or the
  server's Retry-After. A `--batch` no longer builds a book with local
  metadata only, and then skips it, because of one busy answer. A server
  that fails every try gets one try a request for the next ten minutes, so
  a catalog that's down doesn't stall a batch.
- One run at a time works on a folder: a run that would change files where
  another is working (the same folder, or one inside or above it) exits with
  the new status 75 and changes nothing, quietly with `--quiet`, so a
  scheduled `--batch` that starts before the last one ends leaves it be. Dry
  runs and a plain `--audit` aren't held back.
- A folder that doesn't exist exits with status 2 (bad usage) rather than 1;
  the README lists the exit codes.
- `--notify` sends only after runs in which a book was written or failed
  (`--notify-on always` for the old behavior).
- Values in the config file are checked like options on the command line: a
  wrong one is an error instead of being used as it is.

### Fixed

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
