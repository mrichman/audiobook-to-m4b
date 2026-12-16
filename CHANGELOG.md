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

- A folder that doesn't exist exits with status 2 (bad usage) rather than 1;
  the README lists the exit codes.
- `--notify` sends only after runs in which a book was written or failed
  (`--notify-on always` for the old behavior).
- Values in the config file are checked like options on the command line: a
  wrong one is an error instead of being used as it is.

### Fixed

- Parts of a book in a series folder (`Author/Series/Title CD1`) were merged
  into the series folder itself.
- `--dedupe --abs-scan` stopped with an error when a removed copy had
  listening progress.
- `--fix all` converted loose files where they lay, naming the new `.m4b`
  after the author or library folder; they're now left for `--organize`.
- A book encoded in parts as AAC came out slightly longer than its source.
- Output from FFmpeg that isn't valid UTF-8 (a file name mangled by a network
  share) no longer stops a run.
