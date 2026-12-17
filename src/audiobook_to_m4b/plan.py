"""A book's plan: what will be built from which files, and where it goes."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
lazy import math
lazy import statistics

lazy import truststore

from . import filecache, output
from .archive import library_archive
from .audible import apply_lookup, audnexus_chapters, largest_image, lookup_online
from .audible_files import require_key
from .catalogs import apply_elsewhere, librivox_titles, lookup_elsewhere
from .chapters import audible_chapter_starts, embedded_chapters, silence_chapter_starts
from .constants import MP4_EXTS, SKIP_DIRS
from .discovery import (
    decoded_duration,
    find_audio,
    find_cover,
    is_audio,
    load_track,
    packet_duration,
    timeline_position,
)
from .encode import plan_audio
from .gutenberg import gutenberg_titles
from .metadata import add_sort_tags, build_metadata, clean_title, file_chapter_titles
from .output import result, say, warn
from .report import quality_report
from .transcribe import listen_to_credits, narration_titles
from .util import die, fmt_time, norm, pmap, safe_name

if TYPE_CHECKING:
    from .audible import Lookup
    from .catalogs import OtherLookup
    from .discovery import Track
    from .encode import AudioPlan
    from .options import Options
    from .transcribe import Credits


@dataclass
class BookPlan:
    directory: Path
    tracks: list[Track]
    meta: dict[str, str]
    extra: dict[str, str]
    audio: AudioPlan
    durations: list[float]  # how long each file lasts in the output
    concat_durations: list[float]  # each file's slot in the concat list
    file_starts: list[float]
    total: float
    chapters: list[tuple[float, float, str]]
    output: Path
    cover: Path | None = None
    cover_track: Path | None = None
    cover_url: str | None = None
    lookup: Lookup | None = None
    other_lookup: OtherLookup | None = None  # LibriVox and Open Library, when Audible lacks it
    filled: list[str] = field(default_factory=list)
    credits: Credits | None = None
    notes: list[str] = field(default_factory=list)
    words: list[int] | None = None
    quality: list[str] = field(default_factory=list)
    replaces: list[Path] = field(default_factory=list)  # old copies, archived on success
    archive_dir: Path | None = None  # where sources/old copies go
    source_base: Path | None = None  # sources keep their paths below this when archived


def title_matches(name: str, title: str, author: str) -> bool:
    want = norm(clean_title(title))
    have = norm(clean_title(name))
    return bool(want) and have in (want, f"{norm(author)} {want}")


def author_dirs(root: Path, author: str) -> list[Path]:
    names = {norm(a) for a in [author, *re.split(r"\s*(?:,|;|&|\band\b)\s*", author)] if a}
    return [p for p in root.iterdir() if p.is_dir() and norm(p.name) in names]


def existing_copy(root: Path, title: str, author: str) -> tuple[Path, list[Path]] | None:
    """A copy of this book already in the library: (where to write, files it replaces).

    Writing over the same path keeps the book the same item in Audiobookshelf,
    and with it your listening progress and bookmarks.
    """
    for adir in author_dirs(root, author):
        for dirpath, dirnames, filenames in os.walk(adir):
            here = Path(dirpath)
            dirnames[:] = sorted(
                x
                for x in dirnames
                if not x.startswith(".")
                and x not in SKIP_DIRS
                and len(here.relative_to(adir).parts) < 3
            )
            for f in sorted(filenames):
                path = here / f
                if is_audio(path) and title_matches(path.stem, title, author):
                    if path.suffix.lower() in MP4_EXTS:
                        return path, [path]
                    return path.with_suffix(".m4b"), [path]
            for x in dirnames:
                folder = here / x
                if not title_matches(x, title, author):
                    continue
                audio = list(find_audio(folder, None))
                if not audio:
                    continue
                mp4 = [p for p in audio if p.suffix.lower() in MP4_EXTS]
                out = mp4[0] if len(mp4) == 1 else folder / f"{safe_name(title)}.m4b"
                return out, sorted(set(audio) | {out} if out.exists() else set(audio))
    return None


def output_for(
    d: Path, meta: dict[str, str], extra: dict[str, str], args: Options
) -> tuple[Path, list[Path]]:
    """Where the book goes, and the old copies it replaces there."""
    replaces: list[Path] = []
    if args.output:
        out = Path(args.output).expanduser().resolve()
    else:
        name = f"{safe_name(meta['title'])}.m4b"
        if args.output_dir:
            root = Path(args.output_dir).expanduser().resolve()
            found = (
                existing_copy(root, meta["title"], meta["artist"])
                if args.replace_existing and root.is_dir()
                else None
            )
            if found:
                out, replaces = found
            elif args.layout in ("abs", "author-title"):
                parts = [safe_name(meta["artist"])]
                if args.layout == "abs" and extra.get("series"):
                    parts.append(safe_name(extra["series"]))
                parts.append(safe_name(meta["title"]))
                out = root.joinpath(*parts, name)
            else:
                out = root / name
        else:
            out = d / name
    if out.suffix.lower() not in (".m4b", ".m4a", ".mp4"):
        out = out.with_suffix(".m4b")
    return out, replaces


def plan_book(
    d: Path, args: Options, files: list[Path] | None = None, cover_dir: Path | None = None
) -> BookPlan:
    """Plan the book in folder d (its audio files, or the files given, which
    can sit elsewhere: the parts of a book split across folders)."""
    try:
        return _plan_book(d, args, files, cover_dir)
    finally:
        filecache.save()  # packet sums and silences, for the next run


def _plan_book(
    d: Path, args: Options, files: list[Path] | None, cover_dir: Path | None
) -> BookPlan:
    out_arg = Path(args.output).expanduser().resolve() if args.output else None
    files = files or find_audio(d, out_arg)
    if not files:
        die(f"no audio files found in {d}")
    require_key(files)
    say(f"Scanning {len(files)} file(s) in {d} ...")
    tracks = pmap(load_track, files)
    videos = [t.path.name for t in tracks if t.video]
    if videos:
        tracks = [t for t in tracks if not t.video]
        if not tracks:
            die(f"{d} holds only video files ({', '.join(videos[:3])})")
        warn(
            f"leaving out {len(videos)} video file(s): {', '.join(videos[:3])}"
            + (" ..." if len(videos) > 3 else "")
        )
    meta, extra = build_metadata(tracks, d, args)

    audio = plan_audio(tracks, args)
    # Copied packets occupy their full length, priming/padding included.
    measure = packet_duration if audio.mode == "copy" else decoded_duration
    # The concat demuxer reads durations in microseconds. Round up so a file
    # never starts before the previous one ends.
    durations = [math.ceil(x * 1e6) / 1e6 for x in pmap(measure, tracks)]
    file_starts: list[float] = [sum(durations[:i]) for i in range(len(durations))]
    total = sum(durations)
    concat_durations = durations
    if audio.mode == "copy":
        # The concat demuxer moves each file back by its start time (MP3
        # priming the decoder would trim). Copied packets keep that priming,
        # so lengthen each slot by the next file's shift to keep them abutting.
        st = [t.start_time for t in tracks] + [0.0]
        concat_durations = [
            math.ceil((d - st[i] + st[i + 1]) * 1e6) / 1e6 for i, d in enumerate(durations)
        ]

    titles_spec = args.chapter_titles or ""
    if (
        args.lookup
        or args.asin
        or titles_spec.startswith(("gutenberg", "librivox"))
        or titles_spec == "audible"
        or args.chapters == "audible"
        or args.cover_source == "online"
    ):
        # Verify HTTPS against the OS trust store (as curl and browsers do)
        # rather than the CA bundle OpenSSL was built with, which can be stale.
        truststore.inject_into_ssl()

    notes: list[str] = []
    credits = None
    lk: Lookup | None = None
    other: OtherLookup | None = None
    filled: list[str] = []
    if args.lookup or args.asin:
        if args.listen and not args.asin:
            credits = listen_to_credits(tracks, file_starts, args)
        explicit = {
            k
            for k in ("author", "narrator", "year", "genre", "description", "series", "publisher")
            if getattr(args, k)
        }
        try:
            lk = lookup_online(args, meta, extra, total / 60, credits)
            filled = apply_lookup(lk, meta, extra, explicit, tracks[0].tags)
        except OSError as e:  # network errors; the conversion doesn't need them
            warn(f"online lookup failed ({e}); using local metadata only")
        if lk and not lk.work:  # not sold by Audible: a public-domain recording?
            try:
                other = lookup_elsewhere(meta, total)
                filled += apply_elsewhere(other, meta, extra, explicit, tracks[0].tags)
                notes += other.notes
            except (OSError, ValueError) as e:
                warn(f"LibriVox and Open Library lookup failed ({e})")

    # ---- chapters
    per_file = file_chapter_titles(
        tracks, args.chapters if args.chapters in ("title", "filename", "number") else "auto"
    )
    mode = args.chapters
    if mode == "auto" and any(len(t.chapters) >= 2 for t in tracks):
        mode = "embedded"
    starts: list[float]
    titles: list[str | None]
    asin = (lk.edition.get("asin") if lk and lk.edition else None) or extra.get("asin")
    audnexus: dict[str, Any] | None = None
    if mode == "audible" or titles_spec == "audible":
        if not asin:
            die("Audible chapters need the edition's ASIN: use --lookup or --asin")
        try:
            audnexus = audnexus_chapters(asin, args.region)
        except (OSError, LookupError, ValueError) as e:
            if mode == "audible":
                die(f"couldn't get Audible's chapters: {e}")
            notes.append(f"chapter titles not used: {e}")
    if mode == "embedded":
        starts, titles = embedded_chapters(tracks, file_starts, per_file)
        notes.append("chapters from the input files' own markers")
    elif mode == "silence":
        say("Finding chapter breaks (decoding the audio) ...")
        starts = silence_chapter_starts(tracks, durations, args.silence_db, args.silence_min)
        titles = [None] * len(starts)
    elif mode == "audible":
        assert audnexus is not None
        say("Matching Audible's chapters to the audio ...")
        try:
            starts, atitles, how = audible_chapter_starts(
                audnexus, total, tracks, durations, args.audible_tolerance / 100
            )
        except LookupError as e:
            die(str(e))
        titles = list(atitles)
        notes.append(f"chapters from Audible {asin}: {how}")
        theirs = (
            audnexus["runtimeLengthMs"]
            - (audnexus.get("brandIntroDurationMs") or 0)
            - (audnexus.get("brandOutroDurationMs") or 0)
        ) / 1000
        if abs(total / theirs - 1) > 0.03:
            notes.append(
                f"Audible's chapter times stretched {(total / theirs - 1) * 100:+.1f}% "
                "to fit this recording"
            )
    else:
        starts, titles = list(file_starts), list[str | None](per_file)

    words = None
    if titles_spec == "narration":
        heard, summary = narration_titles(tracks, file_starts, starts, args)
        titles = [h or t for h, t in zip(heard, titles)]
        notes.append(f"chapter titles from the narration: {summary}")
    elif titles_spec:
        named: list[str] = []
        source = ""
        section_secs: list[float] = []
        try:
            if titles_spec == "audible":
                if audnexus:
                    named = [
                        c.get("title") or f"Chapter {i}"
                        for i, c in enumerate(audnexus["chapters"], 1)
                    ]
                    source = f"Audible {asin}"
            elif titles_spec.startswith("gutenberg"):
                spec = titles_spec
                if spec == "gutenberg" and other and other.recording and other.recording.gutenberg:
                    spec = f"gutenberg:{other.recording.gutenberg}"  # the text LibriVox read
                named, words, source = gutenberg_titles(spec, meta)
            elif titles_spec.startswith("librivox"):
                named, section_secs, source = librivox_titles(titles_spec, meta, total, other)
            else:
                path = Path(titles_spec).expanduser()
                if not path.is_file():
                    die(
                        f"--chapter-titles: {titles_spec} is neither a file nor one of "
                        "gutenberg[:ID], librivox[:ID], audible, narration"
                    )
                named = [
                    ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()
                ]
                source = str(path)
        except (OSError, LookupError, ValueError) as e:
            notes.append(f"chapter titles not used: {e}")
        if named and len(named) != len(starts):
            notes.append(
                f"chapter titles not used: {source} has {len(named)}, the audio has "
                f"{len(starts)} chapters"
            )
            words = None
        elif named:
            titles = list(named)
            msg = f"chapter titles from {source}"
            lengths = [b - a for a, b in zip(starts, [*starts[1:], total])]
            if words and len(words) > 2:
                r = statistics.correlation(words, lengths)
                msg += f" (chapter lengths vs. word counts: r = {r:.3f}"
                msg += "; low, so check that they line up)" if r < 0.9 else ")"
            elif len(section_secs) > 2 and len(set(section_secs)) > 1:
                r = statistics.correlation(section_secs, lengths)
                msg += f" (chapter lengths vs. its sections': r = {r:.3f}"
                msg += "; low, so check that they line up)" if r < 0.9 else ")"
            notes.append(msg)
    named_titles = [t or f"Chapter {i}" for i, t in enumerate(titles, 1)]
    ends = [*starts[1:], total]
    chapters = [(s, e, t) for s, e, t in zip(starts, ends, named_titles)]

    # ---- cover
    cover = cover_track = cover_url = None
    if args.cover:
        cover = Path(args.cover).expanduser().resolve()
        if not cover.is_file():
            die(f"cover {cover} not found")
    elif args.cover_source != "online" or not (lk and lk.edition):
        cover = find_cover(d) or (find_cover(cover_dir) if cover_dir else None)
        if cover is None and tracks[0].has_art:
            cover_track = tracks[0].path
    if (
        not args.cover
        and lk
        and lk.edition
        and args.cover_source != "local"
        and (args.cover_source == "online" or (cover is None and cover_track is None))
    ):
        cover_url = largest_image(lk.edition)
        if cover_url:
            cover = cover_track = None
    elif (
        not args.cover
        and other
        and other.work
        and other.work.cover_url
        and args.cover_source != "local"
        and (args.cover_source == "online" or (cover is None and cover_track is None))
    ):
        cover_url = other.work.cover_url
        cover = cover_track = None

    add_sort_tags(meta, extra)
    output, replaces = output_for(d, meta, extra, args)
    if (output.exists() or replaces) and not args.force and not args.dry_run:
        if replaces:
            die(
                f"a copy of this book is already at {replaces[0]}; use --force to replace "
                "it in place (Audiobookshelf keeps your progress)"
            )
        die(f"{output} exists (use --force to overwrite)")
    archive_dir = None
    if replaces and args.output_dir:
        root = Path(args.output_dir).expanduser().resolve()
        archive_dir = library_archive(root) / output.parent.relative_to(root)

    plan = BookPlan(
        directory=d,
        tracks=tracks,
        meta=meta,
        extra=extra,
        audio=audio,
        durations=durations,
        concat_durations=concat_durations,
        file_starts=file_starts,
        total=total,
        chapters=chapters,
        output=output,
        cover=cover,
        cover_track=cover_track,
        cover_url=cover_url,
        lookup=lk,
        other_lookup=other,
        filled=filled,
        credits=credits,
        notes=notes,
        words=words,
        replaces=replaces,
        archive_dir=archive_dir,
    )
    if args.report:
        plan.quality = quality_report(plan)
    return plan


def print_plan(plan: BookPlan) -> None:
    if output.quiet:
        return
    result(f"\nOutput:   {plan.output}")
    if plan.replaces:
        result(
            f"Replaces: {', '.join(str(p) for p in plan.replaces[:3])}"
            + (f" and {len(plan.replaces) - 3} more" if len(plan.replaces) > 3 else "")
            + "\n          (in place, so Audiobookshelf keeps your progress; the old "
            f"files go to {plan.archive_dir})"
        )
    if plan.cover_url:
        cover_desc = f"from Audible ({plan.cover_url})"
    elif plan.cover_track:
        cover_desc = f"embedded art from {plan.cover_track.name}"
    else:
        cover_desc = str(plan.cover or "none")
    result(f"Cover:    {cover_desc}")
    if plan.credits:
        result(f"Credits:  heard {plan.credits}")
    lk = plan.lookup
    if lk:
        if lk.edition:
            result(
                f"Online:   Audible {lk.edition.get('asin')} ({lk.reason}); "
                f"filled: {', '.join(plan.filled) or 'nothing new'}"
            )
            rt = lk.edition.get("runtime_length_min") or 0
            if rt and abs(rt - plan.total / 60) > max(3.0, 0.02 * rt):
                result(
                    f"          note: Audible lists {rt} min, your files are "
                    f"{plan.total / 60:.0f} min; check it's the same recording "
                    "(or that none of your files are missing)."
                )
        elif lk.work:
            result(
                f"Online:   title found, but not which edition ({lk.others} candidates); "
                f"filled: {', '.join(plan.filled) or 'nothing new'}.\n"
                "          Narrator/publisher/description need --asin; see -n --lookup "
                "in a terminal to pick one."
            )
        elif plan.other_lookup and (plan.other_lookup.recording or plan.other_lookup.work):
            result(
                f"Online:   not on Audible; found {plan.other_lookup.found}; "
                f"filled: {', '.join(plan.filled) or 'nothing new'}"
            )
        else:
            result(
                f"Online:   {lk.reason}"
                + (", nor on LibriVox or Open Library" if plan.other_lookup else "")
            )
    result(f"Audio:    {plan.audio.summary}")
    result(f"Length:   {fmt_time(plan.total)} in {len(plan.chapters)} chapters\n")
    shown = {
        **plan.meta,
        **{f"+{k}": v for k, v in plan.extra.items() if not k.startswith("sort_")},
    }
    for k, v in shown.items():
        v1 = v.replace("\n", " ")
        result(f"  {k:13} {v1[:90]}{'...' if len(v1) > 90 else ''}")
    if plan.extra:
        result("  (+ written with mutagen after muxing)")
    result(f"  {'+sort':13} {plan.extra['sort_name']} / {plan.extra['sort_artist']}")
    result()
    for n in plan.notes:
        result(f"  {n}")
    if plan.notes:
        result()
    for start, _, name in plan.chapters:
        i, within = timeline_position(plan.file_starts, start)
        where = plan.tracks[i].path.name + (f" @ {fmt_time(within)}" if within > 1 else "")
        result(f"  {fmt_time(start):>9}  {name}   [{where}]")
    result()
    if plan.quality:
        result("Quality:")
        for line in plan.quality:
            result(f"  {line}")
        result()
