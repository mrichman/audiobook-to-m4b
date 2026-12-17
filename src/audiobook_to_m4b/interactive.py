"""Interactive mode (--interactive): ask, recommend, confirm, then build."""

import argparse
import os
import re
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import math
lazy import shlex

lazy import truststore

from . import output
from .audible import placeholder_author
from .audiobookshelf import abs_scan
from .batch import find_book_dirs, run_batch, up_to_date
from .build import build_book
from .constants import APPLE_PLAYABLE, DEFAULT_ARCHIVE, DISC_RE
from .discovery import find_audio, find_cover, load_track
from .encode import copy_blocker
from .library.run import run_library
from .metadata import build_metadata, split_series_title
from .options import build_parser, parse_args
from .output import ExitCode, error
from .plan import plan_book, print_plan
from .routing import Routed
from .runlock import run_lock
from .transcribe import whisper_exe
from .util import BookError, die, fmt_bytes, fmt_time, pmap

if TYPE_CHECKING:
    from .discovery import Track
    from .options import Options


class Cancelled(Exception):
    """The user quit the questions."""


def interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def say(msg: str = "") -> None:
    """Questions and what they're about: shown even with --quiet."""
    output.say(msg, always=True)


def ask(question: str, default: str = "") -> str:
    """A typed answer: Enter keeps the default, q quits."""
    try:
        ans = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        raise Cancelled from None
    if ans.lower() in ("q", "quit"):
        raise Cancelled
    return ans or default


def ask_yes(question: str, default: bool) -> bool:
    while True:
        ans = ask(f"{question} ({'Y/n' if default else 'y/N'})").lower()
        if not ans:
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False


def ask_choice(question: str, options: list[tuple[str, str]], default: str) -> str:
    """The key of one of options (key, label); the default is the one recommended."""
    keys = [k for k, _ in options]
    if default not in keys:
        default = keys[0]
    say(f"\n{question}")
    for i, (key, label) in enumerate(options, 1):
        say(f"  {i}. {label}{'   <- recommended' if key == default else ''}")
    while True:
        ans = ask(f"Choose 1-{len(options)}", str(keys.index(default) + 1))
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            return keys[int(ans) - 1]


def drop_options(argv: list[str], dests: set[str], ap: argparse.ArgumentParser) -> list[str]:
    """argv without the options (and their values) that set any of dests."""
    acts = {s: a for a in ap._actions for s in a.option_strings}
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        a = acts.get(tok.split("=", 1)[0]) if tok.startswith("-") else None
        if a is None or a.dest not in dests:
            out.append(tok)
            i += 1
            continue
        i += 1
        if "=" in tok or a.nargs == 0:
            continue
        if a.nargs is None:
            i += 1  # its value
        elif (
            a.nargs == "?"
            and i < len(argv)
            and not argv[i].startswith("-")
            and (a.choices is None or argv[i] in a.choices)
        ):
            i += 1
    return out


def suggest_aac_bitrate(src_kbps: int, channels: int, lossless_src: bool) -> int:
    """The smallest usual AAC rate at or above the source's, so re-encoding adds
    as little loss as it can; for lossless sources, a rate transparent for speech."""
    if lossless_src or not src_kbps:
        return 64 if channels == 1 else 128
    return next((r for r in (32, 48, 64, 96, 128, 160, 192, 256) if r >= src_kbps), 256)


def book_questions(
    root: Path, args: Options, tracks: list[Track], prev: dict[str, Any]
) -> list[str]:
    """Ask how to build the book in root; return the options the answers mean.
    prev holds the last answers (used as defaults when they're changed)."""
    total = sum(t.duration for t in tracks)
    t0 = tracks[0]
    codecs = sorted({t.codec for t in tracks})
    channels = max((t.channels or 2) for t in tracks)
    rate = max((t.sample_rate or 44100) for t in tracks)
    src_bytes = sum(t.path.stat().st_size for t in tracks)
    src_kbps = round(src_bytes * 8 / total / 1000) if total else 0
    markers = sum(len(t.chapters) for t in tracks)
    past = sum(1 for t in tracks for s, _, _ in t.chapters if s >= t.duration - 0.5)
    has_cover = bool(find_cover(root)) or any(t.has_art for t in tracks)

    say(
        f"\nFound {len(tracks)} {'/'.join(c.upper() for c in codecs)} file"
        f"{'s' if len(tracks) != 1 else ''}, {fmt_time(total)}"
        f"{' (estimated)' if any(t.duration_estimated for t in tracks) else ''}, "
        f"{fmt_bytes(src_bytes)} (~{src_kbps} kbps, {rate} Hz, "
        f"{'mono' if channels == 1 else 'stereo' if channels == 2 else f'{channels} ch'}); "
        f"cover: {'yes' if has_cover else 'none'}; chapter markers: {markers or 'none'}"
        + (f" ({past} past the end of the audio)" if past else "")
    )

    opts: list[str] = []

    # ---- audio
    copyable = copy_blocker(tracks) is None
    lossless_src = all(t.lossless for t in tracks)
    alac_kbps = rate * channels * 16 / 1000 * 0.45  # ALAC on speech: ~45% of PCM
    aac_kbps = suggest_aac_bitrate(src_kbps, channels, lossless_src)
    choices: list[tuple[str, str]] = []
    if copyable and t0.codec in APPLE_PLAYABLE:
        choices.append(
            (
                "copy",
                f"Keep the {t0.codec.upper()} audio as it is: no re-encoding, "
                f"about {fmt_bytes(src_bytes)}",
            )
        )
    choices.append(
        (
            "alac",
            f"Lossless ALAC, about {fmt_bytes(total * alac_kbps * 125)}: "
            "nothing lost"
            + (
                ""
                if lossless_src
                else f", but ~{alac_kbps / max(src_kbps, 1):.0f}x the size of "
                "your files for the same sound"
            ),
        )
    )
    choices.append(
        (
            "aac",
            f"AAC at {aac_kbps} kbps, about {fmt_bytes(total * aac_kbps * 125)}"
            ": small; re-encoding "
            + (
                "loses a little quality"
                if not lossless_src
                else "is lossy but transparent for speech"
            ),
        )
    )
    if copyable and t0.codec not in APPLE_PLAYABLE:
        choices.append(
            (
                "copy",
                f"Keep the {t0.codec.upper()} frames as they are, about "
                f"{fmt_bytes(src_bytes)}: no loss, but Apple Books and iOS "
                "players can't play it",
            )
        )
    rec = "copy" if copyable and t0.codec in APPLE_PLAYABLE else "alac"
    audio = ask_choice(
        "Audio:", choices, prev.get("audio") or (args.audio if args.audio != "auto" else rec)
    )
    prev["audio"] = audio
    opts += ["--audio", audio]
    if audio == "aac":
        br = ask("AAC bitrate", prev.get("bitrate") or args.bitrate or f"{aac_kbps}k")
        prev["bitrate"] = br
        opts += ["--bitrate", br]

    # ---- Audible
    lookup = ask_yes(
        "\nLook the book up on Audible to fill in the narrator, series, year, "
        "description and cover? (sends the title and author to Audible)",
        prev.get("lookup", True),
    )
    prev["lookup"] = lookup
    if lookup:
        asin = ask(
            "Audible ASIN, if you know it (Enter to search)", prev.get("asin") or args.asin or ""
        )
        prev["asin"] = asin
        opts += ["--asin", asin] if asin else ["--lookup"]

    # ---- chapters
    choices = []
    if markers:
        choices.append(
            (
                "embedded",
                f"The files' own chapter markers ({markers})"
                + (
                    f": {past} start past the end of the audio, so they probably "
                    "come from another release and the rest may be misplaced"
                    if past
                    else ""
                ),
            )
        )
    if len(tracks) > 1:
        choices.append(("title" if markers else "auto", f"One per file ({len(tracks)})"))
    if lookup:
        choices.append(("audible", "Audible's chapter list, placed on the recording's pauses"))
    choices.append(
        (
            "silence",
            "Split where the narrator pauses for long (good when chapters "
            "are separated by silence)",
        )
    )
    if len(tracks) == 1 and not markers:
        choices.append(("number", "One chapter for the whole book"))
    if markers and not past:
        rec = "embedded"
    elif lookup:
        rec = "audible"
    elif len(tracks) > 1 and total / len(tracks) <= 90 * 60:
        rec = "auto"  # files the size of chapters or CD tracks
    else:
        rec = "silence"
    chapters = ask_choice(
        "Chapters:",
        choices,
        prev.get("chapters") or (args.chapters if args.chapters != "auto" else rec),
    )
    prev["chapters"] = chapters
    opts += ["--chapters", chapters]
    if chapters in ("silence", "auto", "title") and whisper_exe(args):
        narr = ask_yes(
            "Name the chapters from the narrator reading each heading "
            '("Chapter 15. The Forest God")? Uses Whisper; slower',
            prev.get("narration", args.chapter_titles == "narration"),
        )
        prev["narration"] = narr
        if narr:
            opts += ["--chapter-titles", "narration"]

    # ---- title, author, series
    meta, extra = build_metadata(tracks, root, args)
    author = meta["artist"]
    title, series, part = meta["title"], extra.get("series"), extra.get("series_part")
    explicit: dict[str, str] = {}
    f_title, f_series, f_part = split_series_title(root.name, author)
    if f_series and f_part and not args.title:
        num = f_part.zfill(2) if f_part.isdigit() else f_part
        whole = f"{f_series} {num} - {f_title}"
        try:
            siblings = [
                x
                for x in root.parent.iterdir()
                if x.is_dir() and x != root and split_series_title(x.name, author)[1] == f_series
            ]
        except OSError:
            siblings: list[Path] = []
        style = ask_choice(
            "Title:",
            [
                (
                    "series",
                    f"{whole}   (keeps the series in order in Plex and other players "
                    "that list books by title)",
                ),
                ("plain", f"{f_title}   (the series and number go in the series tags only)"),
            ],
            prev.get("style") or ("series" if siblings else "plain"),
        )
        prev["style"] = style
        title, series, part = (whole if style == "series" else f_title), f_series, f_part
        explicit.update(title=title, series=series, series_part=part)
    junk_author = placeholder_author(author)
    say(
        f"\n  Title:   {title}\n  Author:  {author}"
        + (
            f"   <- not a name ({'Audible will fill it in' if lookup else 'change it'})"
            if junk_author
            else ""
        )
        + "\n  Series:  "
        + (f"{series}{f' #{part}' if part else ''}" if series else "(none)")
        + (
            "\n  (Audible may fill in or correct these: the plan shows the result)"
            if lookup
            else ""
        )
    )
    if prev.get("edited") or not ask_yes("Use these?", lookup or not junk_author):
        for key, label, cur in (
            ("title", "Title", title),
            ("author", "Author", author),
            ("series", "Series (Enter for none)", series or ""),
            ("series_part", "Number in the series", part or ""),
        ):
            val = ask(label, prev.get(key) or cur)
            prev[key] = val
            if (val and val != cur) or key in explicit:
                explicit[key] = val
        prev["edited"] = True
    for key, val in explicit.items():
        if val:
            opts += [f"--{key.replace('_', '-')}", val]

    # ---- output and extras
    if args.output_dir:
        say(
            f"\nThe book goes under {args.output_dir} (output_dir in your config, "
            f"{args.layout} layout)."
        )
    elif not ask_yes(f"\nWrite the .m4b into {root}?", not prev.get("output_dir")):
        out = ask("Folder to write it to", prev.get("output_dir") or "")
        prev["output_dir"] = out
        if out:
            opts += ["--output-dir", out]
    report = ask_yes(
        "Add a quality report on the source audio (damaged frames, files cut off "
        "mid-speech, loudness, runtime against Audible)?",
        prev.get("report", bool(args.report)),
    )
    prev["report"] = report
    if report:
        opts.append("--report")
    if args.abs_url:
        scan = ask_yes(
            "Ask Audiobookshelf to rescan afterwards?", prev.get("abs_scan", bool(args.abs_scan))
        )
        prev["abs_scan"] = scan
        if scan:
            opts.append("--abs-scan")
    arch = ask_yes(
        f"After a verified build, move the source files to "
        f"{args.archive_sources or DEFAULT_ARCHIVE}?",
        prev.get("archive", bool(args.archive_sources)),
    )
    prev["archive"] = arch
    if arch:
        opts += ["--archive-sources", args.archive_sources or DEFAULT_ARCHIVE]
    return opts


# What each mode's questions decide: given on the command line too, the answer wins.
BOOK_DESTS = {
    "audio",
    "bitrate",
    "lookup",
    "asin",
    "chapters",
    "chapter_titles",
    "title",
    "author",
    "series",
    "series_part",
    "output_dir",
    "report",
    "abs_scan",
    "archive_sources",
    "force",
    "audible_tolerance",
    "interactive",
    "dry_run",
}
BATCH_DESTS = {
    "audio",
    "bitrate",
    "lookup",
    "output_dir",
    "layout",
    "jobs",
    "report",
    "abs_scan",
    "archive_sources",
    "batch",
    "interactive",
    "dry_run",
    "output",
    "audit",
    "fix",
    "organize",
    "clean",
    "dedupe",
    "fill",
}
AUDIT_DESTS = {
    "fix",
    "organize",
    "clean",
    "dedupe",
    "fill",
    "only",
    "abs_scan",
    "audit",
    "interactive",
    "dry_run",
    "batch",
    "output",
    "output_dir",
}


def interactive_book(root: Path, base: list[str], ap: argparse.ArgumentParser) -> int:
    args = parse_args(base)
    files = find_audio(root, None)
    say(f"Reading {len(files)} file(s) ...")
    tracks = [t for t in pmap(load_track, files) if not t.video]
    if not tracks:
        die(f"no audio in {root}")
    prev: dict[str, Any] = {}
    opts: list[str] | None = None
    while True:
        if opts is None:
            opts = book_questions(root, args, tracks, prev)
        argv = drop_options(base, BOOK_DESTS, ap) + opts
        final = parse_args(argv)
        trial = replace(final, dry_run=True)
        say("\nPlanning the book ...")
        try:
            plan = plan_book(root, trial)
        except BookError as e:
            say(f"\nThat won't work: {e}")
            m = re.search(r"\(([+-][\d.]+)%\).*--audible-tolerance", str(e))
            if m and ask_yes(
                f"Use Audible's chapters anyway, stretched "
                f"{abs(float(m[1])):.1f}% to fit? (the recording plays at "
                "another speed)",
                True,
            ):
                opts += ["--audible-tolerance", str(math.ceil(abs(float(m[1]))) + 1)]
                continue
            if (
                ask_choice(
                    "What now?",
                    [("change", "Change my answers"), ("quit", "Quit without writing anything")],
                    "change",
                )
                == "quit"
            ):
                raise Cancelled from None
            opts = None
            continue
        say()
        print_plan(plan)
        if plan.output.exists() or plan.replaces:
            where = plan.replaces[0] if plan.replaces else plan.output
            if ask_yes(f"\n{where} already exists. Replace it?", False):
                argv.append("--force")
                final = replace(final, force=True)
        say(f"\nSame as: audiobook-to-m4b {shlex.join(argv)}")
        exists = (plan.output.exists() or plan.replaces) and not final.force
        act = ask_choice(
            "Go ahead?",
            ([] if exists else [("go", "Build it")])
            + [("change", "Change my answers"), ("quit", "Quit without writing anything")],
            "go",
        )
        if act == "quit":
            raise Cancelled
        if act == "change":
            opts = None
            continue
        with run_lock(root, final):
            out = build_book(plan, final)
        if final.abs_scan:
            truststore.inject_into_ssl()
            abs_scan(final, [out])
        return ExitCode.OK


def interactive_batch(
    root: Path, base: list[str], ap: argparse.ArgumentParser, books: list[Path]
) -> int:
    args = parse_args(base)
    done = sum(1 for d in books if up_to_date(d))
    say(
        f"\nFound {len(books)} book folder(s) under {root}"
        + (f"; {done} already have an up-to-date .m4b and will be skipped" if done else "")
        + "."
    )
    prev: dict[str, Any] = {}
    while True:
        opts = ["--batch"]
        audio = ask_choice(
            "Audio:",
            [
                (
                    "auto",
                    "Copy AAC/ALAC as it is; encode everything else (MP3 included) to "
                    "lossless ALAC",
                ),
                ("aac", "AAC: much smaller; re-encoding loses a little quality"),
                (
                    "copy",
                    "Keep MP3 frames as they are: small and lossless, but Apple Books and "
                    "iOS players can't play MP3 in an .m4b",
                ),
            ],
            prev.get("audio") or args.audio,
        )
        prev["audio"] = audio
        opts += ["--audio", audio]
        if audio == "aac":
            br = ask("AAC bitrate", prev.get("bitrate") or args.bitrate or "96k")
            prev["bitrate"] = br
            opts += ["--bitrate", br]
        if ask_yes(
            "Look each book up on Audible for narrator, series, description and "
            "cover? (sends titles and authors to Audible)",
            prev.get("lookup", True),
        ):
            prev["lookup"] = True
            opts.append("--lookup")
        else:
            prev["lookup"] = False
        if args.output_dir:
            say(
                f"Books go under {args.output_dir} (output_dir in your config, "
                f"{args.layout} layout)."
            )
        elif not ask_yes("Write each .m4b into its own folder?", not prev.get("output_dir")):
            out = ask("Folder to write them to", prev.get("output_dir") or "")
            prev["output_dir"] = out
            if out:
                layout = ask_choice(
                    "Folders there:",
                    [
                        ("abs", "Author/Series/Title (Audiobookshelf)"),
                        ("author-title", "Author/Title"),
                        ("flat", "All in one folder"),
                    ],
                    prev.get("layout") or args.layout,
                )
                prev["layout"] = layout
                opts += ["--output-dir", out, "--layout", layout]
        cpus = os.cpu_count() or 2
        jobs = ask(
            f"Books to build at once (this Mac has {cpus} cores; a long book also uses several)",
            prev.get("jobs") or str(max(1, min(4, cpus // 4))),
        )
        prev["jobs"] = jobs
        opts += ["--jobs", jobs]
        if ask_yes("Add a quality report for each book?", prev.get("report", bool(args.report))):
            prev["report"] = True
            opts.append("--report")
        else:
            prev["report"] = False
        if args.abs_url:
            prev["abs_scan"] = ask_yes(
                "Ask Audiobookshelf to rescan afterwards?", prev.get("abs_scan", True)
            )
            if prev["abs_scan"]:
                opts.append("--abs-scan")
        prev["archive"] = ask_yes(
            f"After each verified build, move its source files to "
            f"{args.archive_sources or DEFAULT_ARCHIVE}?",
            prev.get("archive", bool(args.archive_sources)),
        )
        if prev["archive"]:
            opts += ["--archive-sources", args.archive_sources or DEFAULT_ARCHIVE]
        argv = drop_options(base, BATCH_DESTS, ap) + opts
        final = parse_args(argv)
        while True:
            say(f"\nSame as: audiobook-to-m4b {shlex.join(argv)}")
            act = ask_choice(
                "Go ahead?",
                [
                    ("go", f"Build the {len(books) - done} book(s)"),
                    ("preview", "Show each book's plan first (a dry run)"),
                    ("change", "Change my answers"),
                    ("quit", "Quit without writing anything"),
                ],
                "go",
            )
            if act == "quit":
                raise Cancelled
            if act == "preview":
                run_batch(root, replace(final, dry_run=True))
                continue
            break
        if act == "change":
            continue
        if final.jobs > 1 and not isinstance(sys.stdout, Routed):
            sys.stdout, sys.stderr = Routed(sys.stdout), Routed(sys.stderr)
        with run_lock(root, final):
            written, failed = run_batch(root, final)
        if final.abs_scan and written:
            truststore.inject_into_ssl()
            abs_scan(final, written)
        return ExitCode.FAILED if failed else ExitCode.OK


def interactive_audit(root: Path, base: list[str], ap: argparse.ArgumentParser) -> int:
    args = parse_args(base)
    prev: dict[str, Any] = {}
    while True:
        opts = ["--audit"]
        fix = ask_choice(
            "Convert books?",
            [
                ("none", "No, just report"),
                (
                    "playback",
                    "Convert books that won't play on Apple devices (MP3 in .m4b) to ALAC",
                ),
                (
                    "all",
                    "That, and merge books made of separate files and join "
                    "books split across folders",
                ),
                (
                    "tags",
                    "Only take notes such as '(Unabridged)' out of titles, in place",
                ),
            ],
            prev.get("fix") or args.fix or "none",
        )
        prev["fix"] = fix
        if fix != "none":
            opts += ["--fix", fix]
        fill = ask_choice(
            "Fill in missing chapters and covers from Audible?",
            [
                ("none", "No"),
                ("both", "Chapters and covers"),
                ("chapters", "Chapters only"),
                ("covers", "Covers only"),
            ],
            prev.get("fill") or args.fill or "none",
        )
        prev["fill"] = fill
        if fill != "none":
            opts += ["--fill", fill]
        for key, flag, q in (
            ("organize", "--organize", "Move loose books into Author/Title folders?"),
            (
                "clean",
                "--clean",
                "Move leftovers (download notes, .torrent files, unfinished builds) to _replaced/?",
            ),
            (
                "dedupe",
                "--dedupe",
                "Keep the best of each set of duplicate copies (asks for each set)?",
            ),
        ):
            prev[key] = ask_yes(q, prev.get(key, bool(getattr(args, key))))
            if prev[key]:
                opts.append(flag)
        only = ask(
            "Only books whose folder path contains (Enter for all)",
            prev.get("only") or args.only or "",
        )
        prev["only"] = only
        if only:
            opts += ["--only", only]
        changes = len(opts) > 1 + (2 if only else 0)
        if changes and args.abs_url:
            prev["abs_scan"] = ask_yes(
                "Tell Audiobookshelf about the changes (keeps listening progress for moved books)?",
                prev.get("abs_scan", True),
            )
            if prev["abs_scan"]:
                opts.append("--abs-scan")
        argv = drop_options(base, AUDIT_DESTS, ap) + opts
        final = parse_args(argv)
        say(f"\nSame as: audiobook-to-m4b {shlex.join(argv)}")
        if not changes:
            act = ask_choice(
                "Go ahead?",
                [
                    ("go", "Run the report (changes nothing)"),
                    ("change", "Change my answers"),
                    ("quit", "Quit"),
                ],
                "go",
            )
        else:
            act = ask_choice(
                "Go ahead?",
                [
                    ("go", "Show what would change (a dry run), then ask before changing anything"),
                    ("change", "Change my answers"),
                    ("quit", "Quit without changing anything"),
                ],
                "go",
            )
        if act == "quit":
            raise Cancelled
        if act == "change":
            continue
        if not changes:
            return run_library(root, final)  # a report: changes nothing
        run_library(root, replace(final, dry_run=True))
        act = ask_choice(
            "Apply these changes?",
            [
                ("go", "Yes, make the changes above"),
                ("change", "Change my answers"),
                ("quit", "Quit without changing anything"),
            ],
            "quit",
        )
        if act == "quit":
            raise Cancelled
        if act == "change":
            continue
        with run_lock(root, final):
            return run_library(root, final)


def run_interactive(root: Path, argv: list[str]) -> int:
    """Ask what to do in root, recommend options for what's there, show the plan
    and the equivalent command, and act only once it's confirmed."""
    if not interactive_tty():
        error("--interactive needs a terminal to ask questions in")
        return ExitCode.USAGE
    ap = build_parser()
    base = drop_options(argv, {"interactive"}, ap)
    try:
        say(f"Folder: {root}")
        has_own = bool(find_audio(root, None))
        say("Looking for book folders below it ...")
        # CD1/Disc 2 folders are part of the book above them, not books.
        books = [
            d
            for d in find_book_dirs(root, [])
            if d.resolve() != root and not (DISC_RE.match(d.name) and d.parent.resolve() == root)
        ]
        tasks: list[tuple[str, str]] = []
        if has_own:
            tasks.append(("book", "Make one .m4b from the audio in this folder"))
        if books:
            tasks.append(
                ("batch", f"Make an .m4b for every book folder below this one ({len(books)} found)")
            )
        tasks.append(
            ("audit", "Check this folder as a library for problems, and fix them if I want")
        )
        rec = "book" if has_own else ("audit" if len(books) > 20 else "batch")
        say("Enter picks the recommended answer; q quits at any question.")
        task = ask_choice("What do you want to do?", tasks, rec)
        if task == "book":
            return interactive_book(
                root,
                drop_options(
                    base, {"batch", "audit", "fix", "organize", "clean", "dedupe", "fill"}, ap
                ),
                ap,
            )
        if task == "batch":
            return interactive_batch(root, base, ap, books)
        return interactive_audit(root, base, ap)
    except Cancelled:
        say("\nCancelled; nothing was written.")
        return ExitCode.FAILED
