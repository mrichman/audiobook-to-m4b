# <img src="https://raw.githubusercontent.com/mrichman/audiobook-to-m4b/main/assets/logo.svg" alt="audiobook-to-m4b" width="450">

[![CI](https://github.com/mrichman/audiobook-to-m4b/actions/workflows/ci.yml/badge.svg)](https://github.com/mrichman/audiobook-to-m4b/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-mrichman.github.io-blue)](https://mrichman.github.io/audiobook-to-m4b/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/mrichman/audiobook-to-m4b/blob/main/LICENSE)
[![Python 3.15+](https://img.shields.io/badge/python-3.15%2B-blue.svg)](https://www.python.org/downloads/)
[![Free-threaded: no GIL](https://img.shields.io/badge/free--threaded-3.15t%2C%20no%20GIL-8a2be2.svg)](#runs-without-the-gil)
[![FFmpeg 9.1+](https://img.shields.io/badge/FFmpeg-9.1%2B-007808?logo=ffmpeg&logoColor=white)](https://ffmpeg.org/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![basedpyright](https://img.shields.io/badge/basedpyright-checked-42b983)](https://docs.basedpyright.com)

<!-- --8<-- [start:intro] -->
Turn a folder of audiobook files into one chapterized `.m4b` that plays in Apple
Books, iOS players such as Absorb, and Audiobookshelf. It can also check a whole
Audiobookshelf library and fix what it finds.

- **Lossless by default.** AAC and ALAC inputs are copied bit for bit; anything
  else, MP3 included, is encoded to ALAC. Lossy AAC is opt-in.
- **Chapters from wherever they are:** one per file, the inputs' own markers,
  gaps in the audio, or the Audible edition's chapter list snapped to pauses.
- **Chapter titles** from a text file, Project Gutenberg, Audible, or the
  narrator reading each heading aloud (transcribed with Whisper).
- **Metadata** from tags and folder names, optionally filled in from Audible's
  catalog, with series, sort tags and cover art.
- **Checked before anything is replaced:** chapter count, cover, length, tags,
  Apple playability, and that the audio is identical to the source.
- **Whole libraries:** batch conversion, parallel builds with an ETA, and an
  audit that finds and fixes unplayable, split, duplicated or badly tagged books.
<!-- --8<-- [end:intro] -->

## Runs without the GIL

<!-- --8<-- [start:free-threading] -->
audiobook-to-m4b runs on **free-threaded Python** (3.15t), the build of CPython
without the global interpreter lock, and CI tests it there on every push:

```sh
uv tool install --python 3.15t git+https://github.com/mrichman/audiobook-to-m4b
audiobook-to-m4b --version   # Python 3.15.2 free-threaded, no GIL (...)
```

The program does its work on threads: books built side by side (`--jobs`),
files probed and long books encoded in parts on several cores, catalogs looked
up four at a time. Without the GIL those threads really run at once, so what
they share has to be safe on its own:

- **Shared state is changed only under its lock**: the measurements kept for
  each file, catalog lookups, the failure record, the running encoders. Tests
  start 16 threads at once on the file cache, the lookups and the failure
  record. Run without the file cache's lock, that test fails most runs on
  3.15t and never with the GIL: the kind of race the GIL hides.
- **Nothing turns the GIL back on.** The dependencies (mutagen, shtab,
  truststore) are pure Python. Importing a C extension that hasn't declared
  itself safe would quietly bring the GIL back for the whole process; a test
  fails if anything does, and `--version` says so.
- **CI runs the tests on 3.15t**, failing on any warning that the GIL was
  enabled; `just test-ft` runs the whole suite there on your machine.

Expect the same speed as on the usual build: the heavy work is FFmpeg's, in
processes of its own, and the threads mostly wait for it. What 3.15t shows is
that the program needs no GIL to be correct.
<!-- --8<-- [end:free-threading] -->

## Requirements

<!-- --8<-- [start:install] -->
- macOS or Linux
- [uv](https://docs.astral.sh/uv/), which installs Python 3.15 for you if you
  don't have it
- [FFmpeg](https://ffmpeg.org/) 9.1 or newer (`ffmpeg` and `ffprobe` on your
  `PATH`). Older versions work except for keeping MP3s as they are
  (`--audio copy`): 9.0 writes uneven timestamps, and 8.0 and 7.1 write a file
  whose length is wrong, which the checks then refuse. The program warns at
  startup when `--audio copy` runs with an FFmpeg older than 9.1.
- Optional: Whisper, for `--chapter-titles narration` and for matching an
  Audible edition by its opening credits. On Apple Silicon,
  [mlx-whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
  (the `mlx_whisper` command) runs on the GPU, several times faster than
  [OpenAI Whisper](https://github.com/openai/whisper) (`whisper`) on the CPU,
  so it's used first when both are installed, with the `small.en` model, which
  mishears less than OpenAI's default `base.en`. The model is downloaded on
  first use.

On macOS with Homebrew:

```sh
brew install uv ffmpeg
uv tool install mlx-whisper   # optional, Apple Silicon (or: brew install openai-whisper)
```

## Install

There's no release yet, so the package isn't on PyPI: install it from GitHub.

```sh
uv tool install git+https://github.com/mrichman/audiobook-to-m4b
```

This installs the code on `main` and puts `audiobook-to-m4b` on your `PATH` in
its own environment (uv fetches Python 3.15 if you don't have it). To update it
to the newest `main` later, run the same command with `--reinstall`.

To try it without installing:

```sh
uvx --from git+https://github.com/mrichman/audiobook-to-m4b audiobook-to-m4b --help
```

From the first release on, `uv tool install audiobook-to-m4b` will install the
latest release from PyPI instead.

### Check where a release came from

From the first release on, the release workflow signs an attestation for
each file it publishes, saying which commit and workflow built it. With the [GitHub CLI](https://cli.github.com/)
you can check a downloaded wheel or a published image against it:

```sh
gh attestation verify audiobook_to_m4b-0.2.0-py3-none-any.whl --repo mrichman/audiobook-to-m4b
gh attestation verify oci://ghcr.io/mrichman/audiobook-to-m4b:0.2.0 --repo mrichman/audiobook-to-m4b
```

PyPI shows its own attestations for the package on its project page, and the
images also carry an SBOM.

### Shell completion and man page

`--completion SHELL` prints a completion script for bash, zsh, fish, tcsh or
PowerShell, covering every option and its choices. For zsh, put it in a folder
on your `fpath`:

```sh
audiobook-to-m4b --completion zsh > ~/.zfunc/_audiobook-to-m4b   # with fpath+=(~/.zfunc)
audiobook-to-m4b --completion bash > ~/.local/share/bash-completion/completions/audiobook-to-m4b
```

The man page is
[man/audiobook-to-m4b.1](https://github.com/mrichman/audiobook-to-m4b/blob/main/man/audiobook-to-m4b.1)
(`man ./man/audiobook-to-m4b.1` in a checkout), and each GitHub release will
have a copy.

`--version` also names the Python, FFmpeg and Whisper the program would use,
and where each one is: worth pasting into a bug report.
<!-- --8<-- [end:install] -->

## Docker

<!-- --8<-- [start:docker] -->
The image holds the program, Python and FFmpeg 9.1, so you need nothing else
installed. There's no release yet, so no published image either: [build it
yourself](#build-it-yourself) for now. From the first release on, each release
is published as a multi-architecture image (linux/amd64 and linux/arm64):

```sh
docker pull ghcr.io/mrichman/audiobook-to-m4b
```

The default image leaves out Whisper, so `--chapter-titles narration` and
matching an Audible edition by its opening credits aren't available in it. For
those, use the `whisper` tag (or `0.2.0-whisper` for a given release). It adds
Whisper with a CPU-only PyTorch, so it's about 1.2 GB bigger:

```sh
docker pull ghcr.io/mrichman/audiobook-to-m4b:whisper
```

Whisper downloads its model into `/home/abook/.cache/whisper` the first time it
runs; mount a volume on `/home/abook` (see
[below](#keep-settings-and-state-between-runs)) so it's downloaded only once.

The examples below use the name `audiobook-to-m4b`; with the published image,
write `ghcr.io/mrichman/audiobook-to-m4b` instead, or tag it once with
`docker tag ghcr.io/mrichman/audiobook-to-m4b audiobook-to-m4b`.

### Build it yourself

```sh
git clone https://github.com/mrichman/audiobook-to-m4b
cd audiobook-to-m4b
docker build -t audiobook-to-m4b .
docker build --target whisper -t audiobook-to-m4b:whisper .   # with Whisper
```

The image is built for the machine you build it on. To build for another
architecture, such as an Intel NAS from an Apple Silicon Mac:

```sh
docker buildx build --platform linux/amd64 -t audiobook-to-m4b --load .
```

To build for both and push to your registry, use
`--platform linux/amd64,linux/arm64 --push` with a registry tag instead of
`--load`. To use another FFmpeg, change the `mwader/static-ffmpeg` tag in the
Dockerfile's `FROM` line. `docker build --target test .` runs the test suite
against the image's FFmpeg.

### Run

The container works in `/books`. Mount the folder that holds your book folders
there and name the book's folder. Mount the parent rather than the book folder
itself, so the program sees the "Author - Title" folder name it reads metadata
from.

```sh
docker run --rm --user "$(id -u):$(id -g)" -v ~/Downloads:/books \
  audiobook-to-m4b "Brandon Sanderson - The Way of Kings" --dry-run
```

- `--user "$(id -u):$(id -g)"` makes the files it writes yours instead of
  root's.
- Paths given as options are paths inside the container, so mount anything you
  name. For example, to convert every book in Downloads into a library:

  ```sh
  docker run --rm --user "$(id -u):$(id -g)" \
    -v ~/Downloads:/books -v /Volumes/Audiobooks:/library \
    audiobook-to-m4b /books --batch --output-dir /library --layout abs --jobs 4
  ```

- Interactive mode needs a terminal: `docker run --rm -it ... audiobook-to-m4b -i`.
- `--abs-url` must be an address the container can reach. `localhost` is the
  container itself, not your computer.
- Builds decode to the container's `/tmp`, which needs a few GB free for a long
  book. If the container's storage is small, mount a disk there
  (`-v /path/to/scratch:/tmp`).

### Keep settings and state between runs

The program keeps its config file, build logs, record of failed books and
Audible lookup cache under its home folder, `/home/abook` in the container.
`--archive-sources` with no folder also moves sources there. Mount a volume on
it to keep them, and mount your config file if you have one:

```sh
docker run --rm --user "$(id -u):$(id -g)" \
  -v abook-home:/home/abook \
  -v ~/.config/audiobook-to-m4b.toml:/home/abook/.config/audiobook-to-m4b.toml:ro \
  -v ~/Downloads:/books \
  audiobook-to-m4b /books --batch
```
<!-- --8<-- [end:docker] -->

## Quick start

<!-- --8<-- [start:usage] -->
```sh
cd ~/Downloads/"Brandon Sanderson - The Way of Kings"
audiobook-to-m4b --dry-run      # show what would be written
audiobook-to-m4b                # build it
audiobook-to-m4b -i             # ask, recommend, confirm, then build
```

The book is written next to its sources as `<Title>.m4b`. Use `-o FILE` or
`--output-dir DIR` to put it elsewhere.

## Examples

```sh
audiobook-to-m4b . --lookup                  # fill metadata from Audible
audiobook-to-m4b . --asin B0143R3LJM         # use one specific Audible edition
audiobook-to-m4b . --chapters silence --chapter-titles gutenberg
audiobook-to-m4b . --chapters silence --chapter-titles narration
audiobook-to-m4b . --chapters audible --chapter-titles audible --lookup
audiobook-to-m4b . --lookup --chapter-titles librivox   # a LibriVox recording
audiobook-to-m4b Book.m4b --chapters-out ch.txt  # edit ch.txt, then:
audiobook-to-m4b Book.m4b --chapters-in ch.txt   # new chapters, same audio
audiobook-to-m4b . --audio aac -b 64k        # smaller, lossy
audiobook-to-m4b ~/Downloads --batch --lookup --report
audiobook-to-m4b /Volumes/Audiobooks --audit                               # report only
audiobook-to-m4b /Volumes/Audiobooks --audit --fix --organize --abs-scan -n
```

Run `audiobook-to-m4b --help` for every option.
<!-- --8<-- [end:usage] -->

## How it works

<!-- --8<-- [start:how] -->
### Audio

Audio is never re-encoded lossily by default. AAC or ALAC inputs with matching
formats are copied bit for bit; anything else, MP3 included, is encoded to ALAC,
which is lossless.

| `--audio` | What you get |
| --- | --- |
| `auto` (default) | Copy AAC/ALAC, encode everything else to ALAC |
| `alac` | Always lossless ALAC |
| `aac` | Smaller, lossy AAC (`-b 64k` sets the bitrate) |
| `copy` | Keep MP3 frames as they are, about a quarter of ALAC's size, but Apple Books and iOS players can't play MP3 inside an `.m4b` |

`--normalize` evens out loudness. This changes the audio, so it re-encodes.

#### Audible's own files (`.aa`, `.aax`)

These play only in Audible's app. An `.aa` file needs nothing extra: FFmpeg
opens it, and its MP3 or ACELP audio is encoded to ALAC like any other. An
`.aax` file holds AAC encrypted for your Audible account. To read it, give the
account's activation bytes (8 hex digits) as `activation_bytes` in the config
file or with `--activation-bytes`; its AAC is then copied as it is, so the
`.m4b` sounds exactly like the original. Without them, a build stops and says
so. `.aaxc` files, which need a key for each book from Audible, aren't
supported.

A book of an hour or more is encoded in pieces on several cores at once and
joined without a gap or a click, so one long book uses the whole machine.
`--cores` limits the cores used.

### Chapters (`--chapters`)

By default there is one chapter per file, or the inputs' own chapter markers when
they have them (an `.m4b`, or MP3s with ID3 chapters). A chapter that one
file ends with and the next begins with, under a title no other chapter has
("Part 13"), is one chapter the split into files cut in two, and is kept as
one. `silence` splits at long
gaps in the audio; `audible` uses the Audible edition's chapter list, scaled to
your recording and snapped to pauses.

### Chapter titles (`--chapter-titles`)

- A text file with one title per line
- `gutenberg`: the book's text from Project Gutenberg (with `--lookup`, the
  text a LibriVox recording was read from)
- `librivox`: the section titles of the book's LibriVox recording (or
  `librivox:ID` for a given one)
- `audible`: the Audible edition's titles
- `narration`: transcribe each chapter's opening with Whisper and take the
  heading the narrator reads ("Chapter 15. The Forest God")

Titles are used only if their count matches the chapters. Titles taken from file
tags lose the part every file shares, so "The Stormlight Archive [01] The Way Of
Kings [01-01]" becomes "Chapter 1".

### Editing an `.m4b`'s chapters

To fix a misheard or wrong title, or move a chapter's start, without building
the book again:

```sh
audiobook-to-m4b "Tarzan of the Apes.m4b" --chapters-out chapters.txt
# edit chapters.txt: one chapter a line, its start and its title
#   0:00:00 Opening Credits
#   0:00:41.250 Chapter 1: Out to Sea
audiobook-to-m4b "Tarzan of the Apes.m4b" --chapters-in chapters.txt -n  # see the changes
audiobook-to-m4b "Tarzan of the Apes.m4b" --chapters-in chapters.txt
```

The file is rewritten as `--fill` does it: the audio is copied, not re-encoded,
and checked to be unchanged. Give the `.m4b` or the folder holding it. Add
`--abs-scan` to set the new chapters in Audiobookshelf too.

### Metadata

Metadata is read from the first file's tags, filled in from an "Author - Title"
folder name, and can be overridden on the command line. A title that leads with
its series ("The Stormlight Archive [04] Rhythm Of War", "Culture 03 - Use of
Weapons") is split into title and series tags; `--raw-title` keeps it whole.
`--clean-title` drops notes about the recording ("(Unabridged)", "(62kbps)");
books that `--audit --fix` rebuilds always get it. "(Abridged)" stays: it says
what the recording is.
Sort tags are written so "The X" files under X and authors under their last name.

`--lookup` fills gaps from Audible's catalog:

- Facts about the book (author, series) come from any matching title.
- Facts about a recording (narrator, publisher, year, description, ASIN, cover)
  come only from a confirmed edition. An edition is confirmed when its runtime
  agrees and its narrator or publisher matches the opening credits (transcribed
  with Whisper) or, failing that, your tags. You can also pick one from a list,
  or name one with `--asin`.
- An edition confirmed by the credits, picked or named replaces your tags (they
  can be wrong). One matched by tags only fills gaps. Command-line options
  always win.
- For a book Audible doesn't sell, such as a public-domain recording, it asks
  [LibriVox](https://librivox.org/) and [Open Library](https://openlibrary.org/)
  instead. A LibriVox recording of the same length gives the readers (as
  narrator) and "LibriVox" as publisher; any recording of the book gives its
  description and genre; Open Library gives the full author name, the year it
  was first published, and a cover if you have none. These only fill gaps.

### Checks

After building, the file is checked before it replaces anything: chapter count
and QuickTime chapter track (needed by Apple/iOS players), cover, length, tags,
Apple playability, and that the audio is identical to the source (copied
packets, or decoded samples for ALAC).

`--report` adds a quality report on the sources: damaged frames and where they
are, files that start or end mid-speech, loudness, runtime against Audible,
chapters whose pace is off (with `--chapter-titles gutenberg`), and
low-resolution covers.

### Many books (`--batch`)

`--batch` treats the directory as a library: every folder below it that holds
audio files is a book. Books whose `.m4b` is newer than their sources are
skipped.

- `--output-dir` with `--layout abs` writes `Author/Series/Title/` folders for
  Audiobookshelf.
- `--abs-scan` asks Audiobookshelf to rescan afterwards, then sets each rebuilt
  book's chapters there to match the new file (Audiobookshelf otherwise keeps
  the chapter list it stored before), and its narrator, publisher, series and
  ASIN, which Audiobookshelf doesn't read from an `.m4b` or keeps from before.
  The description is sent only where Audiobookshelf has none.
  `--no-abs-sync-chapters` and `--no-abs-sync-details` leave them alone.
- `--archive-sources` moves the source files away after a verified build.
- `--jobs N` builds N books at once, writing each book's output to a log and
  showing an ETA. A book that would leave less than `--min-free` GB free waits
  or is left for later.
- Failed books are remembered and skipped next time until their files change
  (`--retry-failed` tries them again). A long run can be stopped with Ctrl-C or
  SIGTERM, which also removes partial files, and started again with the same
  command. Failures are also recorded in the library under
  `_replaced/_failed/`.
- A book written to a network share (SMB, NFS, AFP) is built on the local disk,
  checked, then copied over and checked again.
- `--notify` posts a summary to a URL (such as an ntfy topic) or runs a command
  at the end: by default only when a book was written or failed.
  `--notify-on failure` sends only when something failed, `--notify-on always`
  after every run.
- `--quiet` (`-q`) prints only warnings, errors and the books written, so a
  scheduled run that finds nothing new prints nothing at all. Both work well
  from cron or a NAS task scheduler:

  ```sh
  audiobook-to-m4b ~/Downloads --batch --output-dir /library --layout abs \
    --quiet --notify https://ntfy.sh/my-topic
  ```

- One run at a time works on a folder. A run that would change files in a
  folder another run is working on (the same one, or one inside or above it)
  exits with status 75 and changes nothing, so a scheduled run that starts
  while the last one is still going leaves it to finish. With `--quiet` it
  prints nothing and exits with status 0, since a NAS's task scheduler
  reports any other status as a failure. Dry runs and a plain `--audit` aren't held back. The check
  covers runs on one computer (or in one container's home folder), not runs
  from two computers on one network share.

### A whole library (`--audit`)

`--audit DIRECTORY` reads an Audiobookshelf library and reports:

- books that won't play in Apple Books or iOS players (MP3 inside `.m4b`), or
  in anything but Audible's app (`.aa` and `.aax` files); `--fix` converts
  them, an `.aax` only with `activation_bytes` set
- books made of separate files, several books sharing a folder, and books loose
  in an author folder (Audiobookshelf then treats the whole folder as one book)
- books split across folders ("Title CD1", "Title [02]", "part 3"). Parts whose
  tags or audio disagree (another narrator, publisher, album or sample rate)
  may be pieces of different editions, so they aren't joined unless you add
  `--force`.
- books split across numbered files in one folder ("Dune, Part I.m4b" to
  "Part IV.m4b", "Title - 01.m4b" to "- 14.m4b"). Only names that are the
  same but for numbers counting 1, 2, ... N count as parts, so a series
  kept in one folder ("01. Paul of Dune", "02. The Winds of Dune") is left
  alone. A book kept as one file per chapter is joined too, when each name
  starts with the book's title (its album tag) before the number:
  "Race and Culture - 01 - Preface", "Race and Culture - 02 - Ch. 1". `--fix all` joins the parts into one `.m4b` named for the book,
  copying AAC or ALAC as it is. The book stays in its folder, where
  Audiobookshelf already saw one book. Parts in different formats, or two files of one size, length
  and chapter list (copies, not parts), are never joined; parts whose tags
  disagree wait for `--force`.
- damaged files, video files, books without chapters or a good cover, and
  chapter titles that name no chapter (each the book's title, maybe with a
  number: "Influencer-001.mp3"). The
  audit only opens each file; `--deep` also decodes every file to the end,
  finding audio that stops short of its length or frames the decoder rejects.
  That takes a while (about 100x real time, spread over all cores), so the
  results are remembered and a later run decodes only new or changed files.
- possible duplicates (the same title, or the same length and a similar title)
- housekeeping: folders without audio, download leftovers, files from
  interrupted builds, Audible files
- tags that disagree with the folders or say nothing useful, and notes in
  `.m4b` titles ("(Unabridged)", "(62kbps)") that `--fix tags` takes out

Then, if you ask:

| Option | What it does |
| --- | --- |
| `--fix` | Converts books that won't play to ALAC `.m4b` in place. `--fix all` also merges separate files and joins split books, whether split across folders or across numbered files. `--fix tags` only takes notes such as "(Unabridged)" or "(62kbps)" out of `.m4b` title tags, in place, without touching the audio; with `--abs-scan`, out of Audiobookshelf's titles too. The old titles are kept in `retitled.json` in the state folder. |
| `--organize` | Moves loose books into `Author/Title` folders. |
| `--clean` | Moves leftovers away (never deletes). Ebooks, documents and your notes stay. |
| `--dedupe` | Keeps the best copy of each recording and moves the rest to `_replaced/_duplicates/`, asking for each set unless `--yes`. |
| `--fill` | Gives books without chapters, or whose chapter titles name no chapter, Audible's chapter list, and books without a good cover Audible's 2400 px one, where Audible has the same book at the same running time. |

`--json` prints the report as JSON instead (each book with its problems, split
books, duplicates, leftovers, and what `--fix`, `--organize` and `--clean` would
do), to track a library over time or feed a dashboard. Its `schema` number goes
up only when a field is renamed, removed or changes meaning:

```sh
audiobook-to-m4b /Volumes/Audiobooks --json | jq '.summary.problems'
```

Each of these turns on `--audit`. Replaced files go to `_replaced/` in the
library, which Audiobookshelf ignores. With `--abs-scan`, moved, merged and
deduplicated books keep their listening progress and bookmarks, and a book
`--organize` moves keeps what was edited in Audiobookshelf (title, authors,
narrators, series, description, tags and the rest), which a scan of its new
folder would otherwise lose. Use `-n` first to see what would change.

Nothing is deleted, so you can always go back, and `_replaced/` grows until you
empty it:

```sh
# Put a book back as it was (a path in the library, or in _replaced/)
audiobook-to-m4b /Volumes/Audiobooks --restore "Ann Lee/Sky"
# Delete what was archived more than 30 days ago (asks first unless --yes)
audiobook-to-m4b /Volumes/Audiobooks --purge-replaced 30
```

If a file is where the old one goes back, `--restore` stops unless you add
`--force`, which moves the file there now into `_replaced/` first, so a restore
can be undone the same way. Each move into `_replaced/` is noted in its
`.moves.jsonl`; files archived before that note existed go back to the same
path below the library. The failure records in `_replaced/_failed/` are never
purged.

### Interactive mode (`-i`)

Asks what to do in the folder (make one book, make every book below it, or check
it as a library), looks at what's there and recommends answers: audio format
with estimated sizes, Audible lookup, the best chapter source, and a
"Series 01 - Title" title when the folder and its neighbours are named that way.
It then shows the plan and the equivalent command line, and changes nothing
until you say so. Enter takes the recommended answer; `q` quits.
<!-- --8<-- [end:how] -->

## Configuration

<!-- --8<-- [start:config] -->
Defaults for any option can go in `~/.config/audiobook-to-m4b.toml`, using the
long option names with underscores:

```toml
region = "uk"
output_dir = "~/Audiobooks"
layout = "abs"
abs_url = "https://abs.example.com"
abs_scan = true
report = true
collection_folders = ["Star Wars", "Star Trek"]
```

Values are checked as they would be on the command line, so a misspelled
choice or a word where a number belongs stops the program, naming the file and
the setting to fix. Options given on the command line override the file.

Keep secrets such as `abs_token` and `activation_bytes` here rather than on the
command line, where other users of the computer can see them in the process
list. The program warns while other users can read a config file that holds
one: `chmod 600 ~/.config/audiobook-to-m4b.toml` keeps it to you (the Docker
example below runs as you, so it can still read it).

The Audiobookshelf API token can be given with `--abs-token` or the `ABS_TOKEN`
environment variable. Build logs, the record of failed books, the locks
of runs in progress, and what reading each file's audio found (its packet
lengths and silences, so a `--dry-run` and the real run after it read the
audio once; a file that changed is read again) are kept in
`~/.local/state/audiobook-to-m4b/`.

### Exit status

| Code | Means |
| --- | --- |
| 0 | done; with `--batch` or `--audit`, every book was |
| 1 | something couldn't be done: a book or item failed (the others were still done), or `ffmpeg` or `ffprobe` is missing |
| 2 | bad options or config values, or the folder doesn't exist |
| 75 | another run is already working on the same folders; nothing was done (try again later). With `--quiet`, 0 instead |
| 130 | interrupted (Ctrl-C or SIGTERM); partial files are removed |
<!-- --8<-- [end:config] -->

## Development

<!-- --8<-- [start:development] -->
```sh
git clone https://github.com/mrichman/audiobook-to-m4b
cd audiobook-to-m4b
uv sync                       # creates .venv with the package and dev tools
uv run audiobook-to-m4b --help
uv run pytest                 # needs ffmpeg; makes its own test audio
uv run pytest -m "not ffmpeg" # the tests that need no FFmpeg, in about a second
uv run ruff check
uv run ruff format
uv run basedpyright          # type check
uv run ty check               # a second type checker
```

The tests generate short tones and covers with FFmpeg and don't touch the
network. What they generate is kept in pytest's cache (keyed on the FFmpeg
version), so later runs copy it; `--cache-clear` makes it afresh. They run in
parallel on every core (pytest-xdist); add `-n0` to run them in one process,
for `pdb` or `-s`. They run in a different random order each time
(pytest-randomly), and a test that leaves the program changed fails: a setting,
a cache, the output streams or the environment. The program sets these once
per run, as a process of its own, but the tests share one process, so a test
that leaked would pass or fail by what ran before it. After a failure the run
prints the `--randomly-seed` that repeats its order; `-p no:randomly` runs the
tests in file order.

`tests/test_properties.py` tests the parsers of names and text (folder names,
series and part numbers, chapter headings, timestamps, the changelog) with
[Hypothesis](https://hypothesis.readthedocs.io/), which tries 100 inputs for
each property; `--hypothesis-profile thorough` tries 5,000. Coverage counts
branches, and `just cov` (and the Docker test stage that CI runs) fails if it
drops below `fail_under` in `pyproject.toml`: raise that as tests are added.

A test that runs ffmpeg, ffprobe or Whisper must be marked
`@pytest.mark.ffmpeg`; one that isn't fails if it tries. Everything above the
FFmpeg calls (reading tags, choosing chapters, planning a book, auditing a
file) can instead use the `fake_media` fixture, which describes files rather
than making them, so `-m "not ffmpeg"` runs without FFmpeg installed.
[CONTRIBUTING.md](https://github.com/mrichman/audiobook-to-m4b/blob/main/CONTRIBUTING.md)
lists what a pull request needs.

With [just](https://github.com/casey/just) installed, the same tasks are
recipes (`just` lists them all):

| Recipe | Does |
| --- | --- |
| `just check` | everything CI runs: lint, type checks (basedpyright, then ty), workflow audit (zizmor), tests |
| `just fmt` | fixes what ruff can, and formats |
| `just test ARGS` | the tests; arguments go to pytest, e.g. `just test -k parts -n0` |
| `just test-fast` | only the tests that need no FFmpeg |
| `just test-ft ARGS` | the tests on free-threaded Python 3.15t, without the GIL, in `.venv-ft` (uv fetches that Python if needed) |
| `just watch ARGS` | the tests that need no FFmpeg, again each time a `.py` file is saved (Enter reruns, q quits) |
| `just cov` | the tests with branch coverage: missing lines in the terminal, the full report in `htmlcov/`; fails below `fail_under` |
| `just run ARGS` | the program from this checkout |
| `just sample-library DIR` | a fake library and downloads folder to try it on (below) |
| `just release X.Y.Z` | sets the version, commits and tags it (see Releasing below) |
| `just hooks` | lint and format check before each commit, and CI's quick checks (lint, type checks, fast tests, zizmor) before each push; `just sync` turns them on too, `--no-verify` skips them once |
| `just docker-build`, `just docker-test` | build the image, and run the tests in it |
| `just docker-build-whisper` | build the image with Whisper, as `audiobook-to-m4b:whisper` |
| `just dist-check` | builds the wheel and sdist, installs the wheel on its own and runs it |
| `just man` | rewrites `man/audiobook-to-m4b.1` from the options (a test checks it's current) |
| `just docs`, `just docs-build` | serve the docs site locally, or build it into `site/` |
| `just workflows` | audits the GitHub workflows with zizmor |

**Trying changes on a library.** `just sample-library /tmp/abooks` makes
`/tmp/abooks/library`, with one book for most problems `--audit` reports (MP3
inside an .m4b, a book split over two folders, a duplicate, loose files, bad
tags, download leftovers and more), and `/tmp/abooks/downloads`, with folders of
MP3s to build. It takes a second and a couple of MB:

```sh
just run /tmp/abooks/library --audit --collection-folder "Star Wars"
just run /tmp/abooks/library --audit --fix all --organize --clean -n
just run /tmp/abooks/downloads --batch -n
```

**Seeing the external commands.** `--debug` (or `AUDIOBOOK_TO_M4B_DEBUG=1`)
prints every ffmpeg, ffprobe and other command to stderr as it starts,
quoted so you can paste it into a shell, and how it ended:

```text
+ [1] ffprobe -v warning -print_format json -show_format -show_streams -show_chapters 'Book/01 Intro.mp3'
+ [2] ffprobe -v warning -print_format json -show_format -show_streams -show_chapters 'Book/02 Rain.mp3'
  [1] ffprobe: exit 0, 0.02 s
```

Commands run side by side, so the number pairs each end with its start.

**macOS.** CI tests on Linux, in the Docker image. The macOS workflow runs the
suite on a macOS runner with Homebrew's FFmpeg every Monday, before every
release, and on demand from the Actions tab.

**Releasing.** Note each change under "Unreleased" in
[CHANGELOG.md](https://github.com/mrichman/audiobook-to-m4b/blob/main/CHANGELOG.md)
as you make it. `just release 0.2.0` runs `just check`, turns "Unreleased" into
"0.2.0" with today's date (refusing if it's empty), sets the version in
`pyproject.toml` and `uv.lock`, commits and tags `v0.2.0`. Pushing the tag
(`git push origin main v0.2.0`) runs the release workflow: the tests on Linux
and macOS and the package check (`scripts/check-dist.sh`, which CI also runs
on every push), then the package to PyPI, the images (with and without Whisper) to
ghcr.io, each with a signed attestation, and a GitHub release whose notes are
that changelog section, with the wheel, sdist and man page attached.

**Docs site.** [zensical.toml](https://github.com/mrichman/audiobook-to-m4b/blob/main/zensical.toml)
builds it from this README: each page in `docs/` includes the sections marked
here with `--8<--` comments, so edit the README, not `docs/`. The docs
workflow builds it for every pull request and publishes it to GitHub Pages.

**Security checks.** CodeQL scans the code and workflows, OpenSSF Scorecard
rates the repository's practices, and zizmor audits the workflows in CI.
Actions are pinned to commit SHAs (Dependabot keeps them current), and
Dependabot waits a week after a release before proposing it.

**Editor.** `.vscode/` points VS Code and VSCodium at `.venv`, formats with Ruff
on save, runs the tests in one process so breakpoints work, and recommends the
Ruff, basedpyright, Python, TOML and just extensions.

### Layout

```text
src/audiobook_to_m4b/
  cli.py             entry point: one book, a batch, a library or interactive mode
  options.py         command-line options, the config file, --version, --completion
  output.py          what it prints where (results, progress, warnings), exit codes
  media.py           ffprobe and FFmpeg's measurements: what a file holds, silences, loudness; versions
  interactive.py     --interactive
  plan.py            what a book will be built from, and where it goes
  build.py           decode, encode, verify, put in place
  encode.py          ffmpeg and the choice of audio format
  parts.py           one long book encoded in pieces on several cores
  verify.py          checks on a finished build
  chapters.py        chapter starts: files, markers, silences, Audible
  chapter_list.py    --chapters-out and --chapters-in: an .m4b's chapters as text
  metadata.py        tags, titles, sort names, MP4 atoms
  discovery.py       finding a book's audio files and cover
  transcribe.py      Whisper (mlx-whisper or OpenAI's): opening credits and spoken headings
  audible.py         Audible catalog and Audnexus
  audible_files.py   Audible's .aa and .aax files: the key for .aax
  catalogs.py        LibriVox and Open Library, for books Audible doesn't sell
  gutenberg.py       chapter titles from Project Gutenberg
  audiobookshelf.py  Audiobookshelf API
  report.py          --report
  batch.py, jobs.py  many books, side by side
  runlock.py         one run at a time per folder
  state.py           the state folder's JSON files, which runs at once share
  filecache.py       packet lengths and silences remembered between runs
  archive.py, fs.py, probe.py, routing.py, net.py, util.py, constants.py
  library/           --audit and what it can fix: audit, fix, organize,
                     splits, housekeeping, duplicates, fill, retitle
tests/                      conftest.py: test audio, fake_media, a fake Audiobookshelf
scripts/sample_library.py   the fake library for trying changes
scripts/manpage.py          writes man/audiobook-to-m4b.1
scripts/changelog.py        release notes from CHANGELOG.md
docs/                       the docs site's pages (their text comes from this README)
```
<!-- --8<-- [end:development] -->

## License

[MIT](https://github.com/mrichman/audiobook-to-m4b/blob/main/LICENSE)
