"""Command-line options and the config file that sets their defaults."""

import argparse
import platform
import re
import shlex
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast, override
lazy import importlib.metadata
lazy import sysconfig
lazy import tomllib

import shtab

from .audible import AUDIBLE_DOMAINS
from .audible_files import check_key
from .constants import CONFIG_PATH, DEFAULT_ARCHIVE, LIBRARY_ARCHIVE, STATE_DIR
from .media import ffmpeg_release, find_whisper, is_mlx_whisper, whisper_version
from .output import warn


@dataclass(frozen=True, slots=True, kw_only=True)
class Options:
    """What a run was asked to do: the command line over the config file.

    parse_args() makes one; build_parser() holds each option's default and
    help, and a test checks that the fields here match its options one for
    one. Change one for a step with dataclasses.replace(options, ...).
    """

    directory: str
    config: str
    # output
    output: str | None
    output_dir: str | None
    layout: Literal["flat", "author-title", "abs"]
    replace_existing: bool
    force: bool
    dry_run: bool
    debug: bool
    quiet: bool
    interactive: bool
    batch: bool
    verify: bool
    report: bool
    archive_sources: str | None
    # library
    audit: bool
    organize: bool
    fix: Literal["playback", "all", "tags"] | None
    clean: bool
    dedupe: bool
    yes: bool
    collection_folders: list[str] | None
    fill: Literal["both", "chapters", "covers"] | None
    limit: int | None
    jobs: int
    cores: int | None
    min_free: float
    retry_failed: bool
    notify: str | None
    notify_on: Literal["change", "failure", "always"]
    only: str | None
    restore: str | None
    purge_replaced: float | None
    json: bool
    deep: bool
    # audio
    audio: Literal["auto", "copy", "alac", "aac"]
    normalize: float | None
    bitrate: str | None
    sample_rate: int | None
    channels: Literal[1, 2] | None
    encoder: str | None
    activation_bytes: str | None
    # chapters
    chapters: Literal["auto", "title", "filename", "number", "embedded", "silence", "audible"]
    silence_db: float
    silence_min: float
    chapter_titles: str | None
    chapters_out: str | None
    chapters_in: str | None
    # metadata
    title: str | None
    author: str | None
    narrator: str | None
    year: str | None
    genre: str | None
    description: str | None
    publisher: str | None
    series: str | None
    series_part: str | None
    raw_title: bool
    clean_title: bool
    cover: str | None
    cover_source: Literal["auto", "local", "online"]
    # online
    lookup: bool
    asin: str | None
    audible_tolerance: float
    region: str
    listen: bool
    whisper: str | None
    whisper_model: str | None
    # Audiobookshelf
    abs_scan: bool
    abs_sync_chapters: bool
    abs_sync_details: bool
    abs_url: str | None
    abs_token: str | None
    abs_library: str | None
    # Not options: set for one step of a library fix.
    strip_part: bool = False  # merging a split book: drop "Part 1" from its title
    author_fallback: str | None = None  # the library's author folder, if tags name nobody


INTERNAL_FIELDS = ("strip_part", "author_fallback")


def python_build() -> str:
    """ " free-threaded, no GIL" on a free-threaded build (3.15t) running
    without the GIL; "" on the usual build."""
    if not sysconfig.get_config_var("Py_GIL_DISABLED"):
        return ""
    if sys._is_gil_enabled():  # pyright: ignore[reportPrivateUsage]  # no public name
        return " free-threaded, but the GIL is on (PYTHON_GIL=1, or a module that needs it)"
    return " free-threaded, no GIL"


def version_report(whisper: str | None = None) -> str:
    """--version: this program's, Python's, FFmpeg's and Whisper's versions,
    and where each one runs from, for a bug report."""
    lines = [
        f"audiobook-to-m4b {importlib.metadata.version('audiobook-to-m4b')}",
        f"Python {platform.python_version()}{python_build()} ({sys.executable})",
    ]
    lines += [f"{t}: not found on PATH" for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if exe := shutil.which("ffmpeg"):
        lines.append(f"FFmpeg {ffmpeg_release() or '(version unknown)'} ({exe})")
    if exe := find_whisper(whisper):
        name = "mlx-whisper" if is_mlx_whisper(exe) else "Whisper"
        lines.append(f"{name} {whisper_version(Path(exe)) or '(version unknown)'} ({exe})")
    else:
        lines.append("Whisper: not found (needed for --chapter-titles narration)")
    return "\n".join(lines)


class VersionAction(argparse.Action):
    def __init__(self, option_strings: list[str], dest: str = argparse.SUPPRESS, **kw: Any) -> None:
        kw.setdefault("help", "show the versions of this program, Python, FFmpeg and Whisper")
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, **kw)

    @override
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        print(version_report(getattr(namespace, "whisper", None)))
        parser.exit()


# Help that gives its own default: "(default: all)", "change (default)", "default -18".
STATED_DEFAULT = re.compile(r"\bdefault(?::|\)| -?\d)")


class HelpFormatter(argparse.ArgumentDefaultsHelpFormatter):
    """Name an option's default only where it says something: not for a
    switch (an off switch's default of True reads as on), not when the
    default is None or False, and not when the help already gives it."""

    @override
    def _get_help_string(self, action: argparse.Action) -> str | None:
        text = action.help or ""
        if (
            action.nargs == 0
            or action.default in (None, False, argparse.SUPPRESS)
            or STATED_DEFAULT.search(text)
        ):
            return text
        return super()._get_help_string(action)


def activation_bytes(value: str) -> str:
    try:
        return check_key(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def completes(action: argparse.Action, kind: object) -> None:
    """What --completion offers for an option's value (shtab.FILE or
    shtab.DIRECTORY). Action has no such field; shtab reads it by name."""
    vars(action)["complete"] = kind


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="audiobook-to-m4b",
        description="Merge audiobook files in a directory into one chapterized .m4b.",
        formatter_class=HelpFormatter,
    )
    completes(
        ap.add_argument(
            "directory",
            nargs="?",
            default=".",
            help="folder with the audio files (with --batch: a library of folders; with "
            "--chapters-in or --chapters-out: an .m4b, or the folder holding it)",
        ),
        shtab.DIRECTORY,
    )
    completes(
        ap.add_argument("--config", default=str(CONFIG_PATH), help="file with default options"),
        shtab.FILE,
    )
    ap.add_argument("--version", action=VersionAction)
    shtab.add_argument_to(
        ap, ["--completion"], help="print a completion script for this shell, e.g. zsh"
    )
    # --completion prints and exits; leave nothing behind for Options.
    next(a for a in ap._actions if a.dest == "completion").default = argparse.SUPPRESS

    g = ap.add_argument_group("output")
    completes(
        g.add_argument("-o", "--output", help="output file (default: <dir>/<title>.m4b)"),
        shtab.FILE,
    )
    completes(
        g.add_argument("--output-dir", help="write books here instead of their own folders"),
        shtab.DIRECTORY,
    )
    g.add_argument(
        "--layout",
        choices=["flat", "author-title", "abs"],
        default="flat",
        help="with --output-dir: flat; author-title (Author/Title/); or abs (Author/Series/Title/)",
    )
    g.add_argument(
        "--no-replace-existing",
        dest="replace_existing",
        action="store_false",
        help="with --output-dir: don't look for a copy of the book already there "
        "(normally it's replaced in place, with --force, so Audiobookshelf "
        "keeps your progress)",
    )
    g.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="overwrite an existing output (also converts an .m4b in place)",
    )
    g.add_argument("-n", "--dry-run", action="store_true", help="print the plan and exit")
    g.add_argument(
        "--debug",
        action="store_true",
        help="show each ffmpeg, ffprobe and whisper command as it runs, ready to paste "
        "into a shell, with its exit status and time (or set AUDIOBOOK_TO_M4B_DEBUG=1)",
    )
    g.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="print only warnings, errors and what was done (no progress, plans or "
        "skipped books): a scheduled --batch that finds nothing new prints nothing",
    )
    g.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="ask what to do here (one book, every book below, or a library "
        "check), recommend options for what's in the folder, then show the "
        "plan and the equivalent command and ask before doing anything",
    )
    g.add_argument(
        "--batch",
        action="store_true",
        help="convert every folder under DIRECTORY that holds audio files",
    )
    g.add_argument(
        "--no-verify",
        dest="verify",
        action="store_false",
        help="skip checking the new file before it replaces anything",
    )
    g.add_argument(
        "--report",
        action="store_true",
        help="report on the source audio: damaged frames, cut-off files, "
        "loudness, runtime, chapter pace, cover size",
    )
    g.add_argument(
        "--archive-sources",
        nargs="?",
        const=DEFAULT_ARCHIVE,
        metavar="DIR",
        help="after a verified build, move the source files to DIR/<folder>",
    )

    g = ap.add_argument_group("library (DIRECTORY is the library's top folder)")
    g.add_argument(
        "--audit",
        action="store_true",
        help="report books that won't play on Apple devices, aren't one .m4b, "
        "share or sit loose in a folder, or lack chapters or a good cover",
    )
    g.add_argument(
        "--organize",
        action="store_true",
        help="(implies --audit) move loose books into Author/Title folders (with "
        "--abs-scan, their progress and bookmarks follow them)",
    )
    g.add_argument(
        "--fix",
        nargs="?",
        const="playback",
        choices=["playback", "all", "tags"],
        help="(implies --audit) convert books that won't play on Apple devices to "
        "one ALAC .m4b in place (all: also merge books made of separate "
        "files, which play fine but take 3-5x the space as ALAC, and join "
        "books split across folders such as 'Title CD1'/'Title CD2' or across "
        "numbered .m4b files such as 'Title, Part 1.m4b'/'Part 2.m4b'); the "
        "old files go to _replaced/ in the library. tags: only take notes such "
        "as '(Unabridged)' or '(62kbps)' out of title tags, in place, and out "
        "of Audiobookshelf's titles with --abs-scan",
    )
    g.add_argument(
        "--clean",
        action="store_true",
        help="(implies --audit) move leftovers to _replaced/ in the library (never "
        "deletes): folders without audio that hold only notes and images, "
        "download leftovers (.torrent, .nfo, .smbdelete*), files from "
        "interrupted builds, and the separate files an .m4b beside them was "
        "made from (when its length matches)",
    )
    g.add_argument(
        "--dedupe",
        action="store_true",
        help="(implies --audit) of each set of copies of the very same recording, "
        "keep the best (a folder of its own, chapters, cover, one file) and "
        "move the others to _replaced/_duplicates/, asking for each set; "
        "with --abs-scan the kept copy takes over their progress and bookmarks",
    )
    g.add_argument("--yes", action="store_true", help="with --dedupe: don't ask, accept each plan")
    g.add_argument(
        "--collection-folder",
        action="append",
        dest="collection_folders",
        metavar="NAME",
        help="a top-level folder holding a franchise by many authors ('Star Wars'), "
        "not one author; repeat it, or set collection_folders = [...] in the "
        "config. Its name is never taken as an author: --fix looks its books "
        "up on Audible (as --lookup), --fill replaces an author tag that only "
        "names it (the edition confirmed by running time), and the audit "
        "doesn't expect tags to name it",
    )
    g.add_argument(
        "--fill",
        nargs="?",
        const="both",
        choices=["both", "chapters", "covers"],
        help="(implies --audit) give books without chapters, or whose chapter titles "
        "name no chapter (each the book's title), Audible's chapter list "
        "(placed on the recording's pauses) and books without a cover, or "
        "with one under 600 px, Audible's 2400 px cover; only where Audible "
        "has the same title and author with the same running time (to 2%%). "
        "An .m4b is rewritten without touching its audio (checked); a folder "
        "of separate files gets a cover.jpg. In a --collection-folder, an "
        "author tag that only names the folder gets the edition's authors",
    )
    g.add_argument("--limit", type=int, help="with --fix or --fill: do at most this many books")
    g.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=1,
        help="with --batch or --fix: build this many books at once (an encode "
        "uses about one CPU core); each book's output then goes to a log "
        f"in {STATE_DIR}/logs/",
    )
    g.add_argument(
        "--cores",
        type=int,
        metavar="N",
        help="CPU cores to use (default: all). A long book (an hour or more) "
        "is encoded in pieces on the cores --jobs leaves free, then "
        "joined seamlessly; --cores 1 encodes each book in one piece",
    )
    g.add_argument(
        "--min-free",
        type=float,
        default=20,
        metavar="GB",
        help="with --batch or --fix: don't start a book that would leave less "
        "free disk space than this",
    )
    g.add_argument(
        "--retry-failed",
        action="store_true",
        help="with --batch or --fix: try books that failed before even if their "
        f"files haven't changed (they are listed in {STATE_DIR}/failed.json)",
    )
    g.add_argument(
        "--notify",
        metavar="URL|COMMAND",
        help="when a --batch or --fix run ends, POST a summary to URL (e.g. an "
        "ntfy.sh topic) or run COMMAND with a title and message as its last "
        "two arguments",
    )
    g.add_argument(
        "--notify-on",
        choices=("change", "failure", "always"),
        default="change",
        help="when --notify sends its summary: change (default): a book was "
        "written or failed; failure: a book failed; always: after every run",
    )
    g.add_argument(
        "--only", metavar="TEXT", help="with --audit: only books whose folder path contains TEXT"
    )
    g.add_argument(
        "--restore",
        metavar="PATH",
        help=f"put back what --fix, --clean, --dedupe and the rest moved to {LIBRARY_ARCHIVE}/ "
        "from PATH (a file or folder as it was in the library, e.g. 'Author/Title', or as it is "
        f"in {LIBRARY_ARCHIVE}/); with --force, a file there now is archived first",
    )
    g.add_argument(
        "--purge-replaced",
        type=float,
        metavar="DAYS",
        help=f"delete what was moved to {LIBRARY_ARCHIVE}/ more than DAYS ago, asking first "
        f"unless --yes (failure records in {LIBRARY_ARCHIVE}/_failed/ stay)",
    )
    g.add_argument(
        "--json",
        action="store_true",
        help="with --audit: print the report as JSON instead of text (books, their problems, "
        "split books, duplicates, leftovers, and what --fix/--organize/--clean would do)",
    )
    g.add_argument(
        "--deep",
        action="store_true",
        help="with --audit: also decode every file to the end, finding damage inside files "
        "that open (slow, about 100x real time over all cores; results are remembered in "
        f"{STATE_DIR}/deep.json, so a later run decodes only new or changed files)",
    )

    g = ap.add_argument_group("audio")
    g.add_argument(
        "--audio",
        choices=["auto", "copy", "alac", "aac"],
        default="auto",
        help="auto: copy AAC/ALAC inputs, encode everything else (MP3 included) "
        "to lossless ALAC; copy: keep the original frames, even MP3 (which "
        "won't play in Apple Books/iOS); alac: lossless; aac: lossy",
    )
    g.add_argument(
        "--normalize",
        nargs="?",
        type=float,
        const=-18.0,
        metavar="LUFS",
        help="even out loudness to this target (re-encodes; default -18)",
    )
    g.add_argument("-b", "--bitrate", help="AAC bitrate, e.g. 64k (--audio aac only)")
    g.add_argument("--sample-rate", type=int, help="output sample rate (alac/aac only)")
    g.add_argument("--channels", type=int, choices=[1, 2], help="output channels (alac/aac)")
    g.add_argument("--encoder", help="ffmpeg AAC encoder (--audio aac only)")
    g.add_argument(
        "--activation-bytes",
        type=activation_bytes,
        metavar="HEX",
        help="the 8 hex digits that open your Audible account's .aax files; best "
        "set as activation_bytes in the config file, out of sight of other users",
    )

    g = ap.add_argument_group("chapters")
    g.add_argument(
        "--chapters",
        default="auto",
        choices=["auto", "title", "filename", "number", "embedded", "silence", "audible"],
        help="auto: the inputs' own markers if they have them, else one per "
        "file named by track title or filename; title/filename/number: one "
        "per file; embedded: the inputs' markers; silence: split at long "
        "gaps; audible: the Audible edition's list, snapped to pauses",
    )
    g.add_argument(
        "--silence-db",
        type=float,
        default=-70.0,
        help="--chapters silence: level counted as silence, in dB",
    )
    g.add_argument(
        "--silence-min",
        type=float,
        default=1.5,
        help="--chapters silence: shortest gap that marks a chapter, in seconds",
    )
    g.add_argument(
        "--chapter-titles",
        metavar="FILE|gutenberg[:ID]|librivox[:ID]|audible|narration",
        help="titles from a file (one per line), Project Gutenberg's text, a LibriVox "
        "recording's sections, the Audible edition, or the narrator reading each heading "
        "(Whisper). Used only if the count matches",
    )
    completes(
        g.add_argument(
            "--chapters-out",
            metavar="FILE",
            help="write the chapters of the .m4b given as DIRECTORY (or the one .m4b in it) "
            "to FILE ('-' for the screen), a line each: '0:12:34 Title'; edit them and put "
            "them back with --chapters-in",
        ),
        shtab.FILE,
    )
    completes(
        g.add_argument(
            "--chapters-in",
            metavar="FILE",
            help="give the .m4b given as DIRECTORY (or the one .m4b in it) the chapters "
            "listed in FILE ('-' to read them from standard input), as --chapters-out writes "
            "them; its audio is copied, not re-encoded, and checked unchanged. With -n, shows "
            "the changes only; with --abs-scan, Audiobookshelf gets them too",
        ),
        shtab.FILE,
    )

    g = ap.add_argument_group("metadata")
    for name in ("title", "author", "narrator", "year", "genre", "description", "publisher"):
        g.add_argument(f"--{name}")
    g.add_argument("--series", help="series name (default: from tags or a 'Series: X #N' comment)")
    g.add_argument("--series-part", help="number within the series")
    g.add_argument(
        "--raw-title",
        action="store_true",
        help="keep the title as tagged: don't move a leading series and number "
        "('The Stormlight Archive [04] Rhythm Of War') into the series tags",
    )
    g.add_argument(
        "--clean-title",
        action="store_true",
        help="drop '(Unabridged)', '(62kbps)' and the like from the title and file name "
        "('(Abridged)' stays)",
    )
    completes(
        g.add_argument(
            "-c", "--cover", help="cover image (default: image in dir, else embedded art)"
        ),
        shtab.FILE,
    )
    g.add_argument(
        "--cover-source",
        choices=["auto", "local", "online"],
        default="auto",
        help="auto: local cover, else Audible's; online: Audible's 2400 px cover "
        "when the edition is confirmed; local: never download one",
    )

    g = ap.add_argument_group("online")
    g.add_argument(
        "-l",
        "--lookup",
        action="store_true",
        help="fill missing metadata from Audible's catalog, or for a book Audible doesn't "
        "sell, from LibriVox (its readers, when the running time matches) and Open Library "
        "(author, year, cover); sends the title and author to them",
    )
    g.add_argument("--asin", help="use this Audible edition's metadata (implies --lookup)")
    g.add_argument(
        "--audible-tolerance",
        type=float,
        default=3.0,
        metavar="PCT",
        help="--chapters audible: how far, in percent, the recording's length "
        "may differ from Audible's, as when a rip plays at another speed "
        "(default 3)",
    )
    g.add_argument(
        "--region",
        choices=sorted(AUDIBLE_DOMAINS),
        default="us",
        help="Audible marketplace to search",
    )
    g.add_argument(
        "--no-listen",
        dest="listen",
        action="store_false",
        help="with --lookup: don't transcribe the opening credits to identify the edition",
    )
    completes(
        g.add_argument(
            "--whisper",
            help="path to the Whisper command, mlx_whisper or whisper (default: the first on "
            "PATH; mlx_whisper, on Apple Silicon's GPU, is several times faster)",
        ),
        shtab.FILE,
    )
    g.add_argument(
        "--whisper-model",
        metavar="MODEL",
        help="Whisper model for credits and chapter titles (default: small.en with "
        "mlx_whisper, base.en with OpenAI's slower whisper); with mlx_whisper, a name "
        "such as small.en means mlx-community/whisper-small.en-mlx, or give a Hugging "
        "Face repo or a folder",
    )

    g = ap.add_argument_group("Audiobookshelf")
    g.add_argument(
        "--abs-scan",
        action="store_true",
        help="ask Audiobookshelf to rescan after writing, then set the new books' "
        "chapters there to match the files",
    )
    g.add_argument(
        "--no-abs-sync-chapters",
        dest="abs_sync_chapters",
        action="store_false",
        help="with --abs-scan: leave Audiobookshelf's stored chapters alone",
    )
    g.add_argument(
        "--no-abs-sync-details",
        dest="abs_sync_details",
        action="store_false",
        help="with --abs-scan: leave the narrator, publisher, series, description and ASIN "
        "Audiobookshelf stored alone (normally a new book's are set from its file, and the "
        "description only where it has none)",
    )
    g.add_argument("--abs-url", help="Audiobookshelf server URL")
    g.add_argument("--abs-token", help="API token (or set ABS_TOKEN)")
    g.add_argument(
        "--abs-library",
        help="library name or ID (default: the one the output is in, or the only one)",
    )
    return ap


# Settings that are secrets: the config file holding one should be its owner's alone.
SECRETS = ("abs_token", "activation_bytes")


def load_config(path: Path, ap: argparse.ArgumentParser) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    warn_if_others_can_read(path, [k for k in data if k.replace("-", "_") in SECRETS])
    actions = {a.dest: a for a in ap._actions}
    cfg: dict[str, Any] = {}
    for k, v in data.items():
        key = k.replace("-", "_")
        if key in actions and key not in ("directory", "config", "help", "version"):
            try:
                cfg[key] = config_value(actions[key], v)
            except ValueError as e:
                ap.error(f"{path}: {k} = {v!r}: {e}")
        else:
            warn(f"{path}: unknown option {k!r} ignored")
    return cfg


def warn_if_others_can_read(path: Path, secrets: list[str]) -> None:
    """Warn when the config file holds secrets and its group or everyone can
    read it, as a file made with the usual umask (022) can."""
    if secrets and path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH):
        warn(
            f"{path} holds {' and '.join(secrets)}, and other users can read it; "
            f"`chmod 600 {shlex.quote(str(path))}` keeps it to you"
        )


def config_value(action: argparse.Action, v: Any) -> Any:  # noqa: ANN401 -- any TOML value
    """A config file value checked as the command line would check it: set
    as defaults, the values would otherwise skip argparse's type and choices."""
    if action.nargs == 0:  # a flag: true or false
        if not isinstance(v, bool):
            raise ValueError("use true or false")
        return v
    if action.nargs == "?" and v is True:  # "fix = true" is a bare --fix
        return action.const
    if isinstance(action, argparse._AppendAction):  # pyright: ignore[reportPrivateUsage]  # no public name
        vs = cast("list[Any]", v) if isinstance(v, list) else [v]
        return [scalar(action, x) for x in vs]
    return scalar(action, v)


def scalar(action: argparse.Action, v: Any) -> Any:  # noqa: ANN401 -- any TOML value
    if isinstance(v, bool | list | dict):
        raise ValueError("expected a single value")  # noqa: TRY004 -- reported as a bad value
    if action.type in (int, float):
        what = "an integer" if action.type is int else "a number"
        try:
            n = float(v)
        except ValueError:
            raise ValueError(f"not {what}") from None
        if action.type is int and not n.is_integer():
            raise ValueError(f"not {what}")
        v = int(n) if action.type is int else n
    elif action.type is None:
        v = str(v)  # year = 1999 for --year
    if action.choices is not None and v not in action.choices:
        raise ValueError("choose from " + ", ".join(map(str, action.choices)))
    return v


def parse_args(argv: list[str] | None = None) -> Options:
    ap = build_parser()
    pre, _ = ap.parse_known_args(argv)
    ap.set_defaults(**load_config(Path(pre.config).expanduser(), ap))
    args = ap.parse_args(argv)
    if args.batch and args.output:
        ap.error("--batch writes one file per book; use --output-dir instead of -o")
    if args.organize or args.fix or args.clean or args.dedupe or args.fill or args.deep:
        args.audit = True  # they work on a library, which the audit reads first
    if args.json and (args.organize or args.fix or args.clean or args.dedupe or args.fill):
        ap.error(
            "--json only reports; run --organize, --fix, --clean, --dedupe or --fill on their own"
        )
    if args.json:
        args.audit = True
    if (args.restore or args.purge_replaced is not None) and (args.audit or args.batch):
        ap.error(
            "--restore and --purge-replaced work on their own: drop --audit, --batch and the rest"
        )
    if args.restore and args.purge_replaced is not None:
        ap.error("--restore or --purge-replaced, not both")
    if args.audit and (args.batch or args.output or args.output_dir):
        ap.error("--audit works on the library in DIRECTORY; drop --batch/-o/--output-dir")
    if args.chapters_in and args.chapters_out:
        ap.error("--chapters-in or --chapters-out, not both")
    if (args.chapters_in or args.chapters_out) and (
        args.audit or args.batch or args.interactive or args.restore or args.output
    ):
        ap.error(
            "--chapters-in and --chapters-out work on one .m4b on their own: drop --audit, "
            "--batch, -i, --restore and -o"
        )
    if args.jobs < 1:
        ap.error("--jobs must be 1 or more")
    return Options(**vars(args))
