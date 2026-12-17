"""Chapter starts: from files, embedded markers, silences or Audible's list."""

import re
from typing import TYPE_CHECKING, Any

from .constants import MIN_CHAPTER
from .filecache import remembered
from .metadata import has_words
from .output import warn
from .transcribe import detect_silence
from .util import fmt_time, norm, pmap

if TYPE_CHECKING:
    from .discovery import Track


# Words that only count: "Part 3", "Track 01", "Disc 2", "001.mp3".
COUNTING_WORDS = re.compile(r"\b(?:part|track|disc|disk|cd|chapter|of|mp3|m4a|m4b|\d+)\b")


def titles_say_nothing(titles: list[str], book: str | None) -> bool:
    """Whether chapter titles name no chapter: every one the same ("Mastery
    (Unabridged)" 22 times), or the book's title and a number ("Influencer-
    001.mp3", "Forces of Nature (Unabridged) - 001"). "Chapter 1" to "Chapter
    40" isn't counted here: that's often what Audible itself has."""
    if len(titles) < 3:
        return False
    if len({t.strip().casefold() for t in titles}) == 1:
        return True
    keys = {re.sub(r"\d+", "#", norm(t)) for t in titles}
    if len(keys) != 1 or not (name := norm(book)):
        return False
    # One number counts the chapters; a part and a chapter number ("Atlas
    # Shrugged Part 1 Chapter 1" to "Part 3 Chapter 10") are a structure.
    numbers = [re.findall(r"\d+", norm(t)) for t in titles]
    if sum(len({int(n[i]) for n in numbers}) > 1 for i in range(len(numbers[0]))) > 1:
        return False

    def words(s: str) -> str:  # both sides alike: "Sea of Tranquility" has an "of"
        return " ".join(COUNTING_WORDS.sub(" ", s).split())

    # A title of numbers ("1984", "11.22.63") leaves nothing to look for.
    return bool(title := words(name)) and words(keys.pop().replace("#", " 0 ")).startswith(title)


def merge_starts(starts: list[float], total: float) -> list[float]:
    merged: list[float] = []
    for st in sorted(starts):
        if total - st < MIN_CHAPTER and merged:
            continue
        if not merged or st - merged[-1] >= MIN_CHAPTER:
            merged.append(st)
    return merged or [0.0]


def timeline_silences(
    tracks: list[Track], durations: list[float], noise_db: float, min_len: float
) -> list[list[tuple[float, float]]]:
    def silences(t: Track, length: float) -> list[tuple[float, float]]:
        found = remembered(
            t.path,
            f"silence {noise_db:g} dB {min_len:g} s {length:.6f}",
            lambda: [list(x) for x in detect_silence(t.path, noise_db, min_len, length)],
        )
        return [(float(a), float(b)) for a, b in found]  # JSON gives lists back

    return pmap(lambda td: silences(*td), list(zip(tracks, durations)))


def silence_chapter_starts(
    tracks: list[Track], durations: list[float], noise_db: float, min_len: float
) -> list[float]:
    """Chapter start times on the output timeline, from long silences.

    A silence inside a file starts a chapter just before the speech after it.
    A file that ends (or begins) with one starts a chapter at the file
    boundary; a file that doesn't carries its chapter into the next file.
    """
    silences = timeline_silences(tracks, durations, noise_db, min_len)
    starts = [0.0]
    offset = 0.0
    for i, (sil, dur) in enumerate(zip(silences, durations)):
        for s, e in sil:
            if e >= dur - 0.6:  # trailing: next file starts a chapter
                if i + 1 < len(tracks):
                    starts.append(offset + dur)
            elif s <= 0.5:  # leading: this file starts a chapter
                starts.append(offset)
            else:
                starts.append(offset + max(s, e - 0.5))
        offset += dur
    return merge_starts(starts, offset)


def embedded_chapters(
    tracks: list[Track], file_starts: list[float], per_file: list[str]
) -> tuple[list[float], list[str | None]]:
    """The inputs' own chapter markers; files without any count as one."""
    starts: list[float] = []
    titles: list[str | None] = []
    before: list[str] = []  # the previous file's chapter titles
    for t, fs, name in zip(tracks, file_starts, per_file):
        names = [x for _, _, x in t.chapters]
        if t.chapters:
            # Markers copied from another release can run past this file's
            # audio; one there would get an end before its start, which
            # FFmpeg refuses ("Chapter end time ... before start").
            past = [s for s, _, _ in t.chapters if s >= t.duration - 0.5]
            if past:
                warn(
                    f"{t.path.name}: {len(past)} of its {len(t.chapters)} chapter markers "
                    f"start past the end of the audio ({fmt_time(t.duration)}), first at "
                    f"{fmt_time(past[0])}; ignoring those. The markers probably come from a "
                    "different release, so the rest may be misplaced too: consider "
                    "--chapters audible or silence"
                )
            for s, _, tagged in t.chapters:
                if s >= t.duration - 0.5:
                    continue
                # A code such as "STORMLIGHT0303P01" is numbered instead.
                title = tagged if tagged and has_words(tagged) else None
                if (
                    s <= 0.5
                    and title
                    and before[-1:] == [title]
                    and before.count(title) == 1
                    and names.count(title) == 1
                ):
                    # The chapter the previous file ended with goes on: the
                    # split into files cut it in two. Only where the titles
                    # tell chapters apart ("Part 13", not every chapter "Mastery").
                    continue
                starts.append(fs + max(0.0, s))
                titles.append(title)
        else:
            starts.append(fs)
            # A placeholder "Chapter N" counts files; leave it to be numbered
            # by its place among all the chapters.
            titles.append(None if re.fullmatch(r"Chapter \d+", name) else name)
        before = names
    pairs = sorted(zip(starts, titles), key=lambda st: st[0])
    out_s: list[float] = []
    out_t: list[str | None] = []
    for s, ti in pairs:
        if out_s and s - out_s[-1] < 0.5:
            continue
        out_s.append(s)
        out_t.append(ti)
    return out_s, out_t


def audible_chapter_starts(
    data: dict[str, Any],
    total: float,
    tracks: list[Track],
    durations: list[float],
    max_diff: float = 0.03,
) -> tuple[list[float], list[str], str]:
    """Audible's chapter list scaled to this recording, snapped to its pauses."""
    intro = (data.get("brandIntroDurationMs") or 0) / 1000
    outro = (data.get("brandOutroDurationMs") or 0) / 1000
    theirs = data["runtimeLengthMs"] / 1000 - intro - outro
    scale = total / theirs
    if abs(scale - 1) > max_diff:
        raise LookupError(
            f"Audible's edition runs {fmt_time(theirs)}, yours "
            f"{fmt_time(total)} ({(scale - 1) * 100:+.1f}%): probably not the "
            "same recording (if it is, at another speed, allow it with "
            "--audible-tolerance)"
        )
    chs = data["chapters"]
    raw = [max(0.0, c["startOffsetMs"] / 1000 - intro) * scale for c in chs]
    raw[0] = 0.0
    gaps: list[tuple[float, float]] = []
    offset = 0.0
    for sil, dur in zip(timeline_silences(tracks, durations, -50, 0.6), durations):
        gaps += [(offset + s, offset + e) for s, e in sil]
        offset += dur
    window = max(10.0, 0.002 * total)
    starts, snapped = [0.0], 0
    for i, r in enumerate(raw[1:], 1):
        # A break moves to a pause at most halfway to its neighbours, and
        # never onto the one before: Audible's part headings last 2 to 7 s
        # ("I. Discover Your Calling", 3 s), and a heading and the chapter
        # after it would otherwise both land on the same pause.
        lo = max(r - window, (raw[i - 1] + r) / 2, starts[-1] + 0.5)
        hi = min(r + window, (r + raw[i + 1]) / 2 if i + 1 < len(raw) else total)
        near = [(abs(e - r), max(s, e - 0.5, lo)) for s, e in gaps if lo < e <= hi]
        if near:
            starts.append(min(near)[1])
            snapped += 1
        else:
            starts.append(max(r, starts[-1] + 0.5))
    titles = [c.get("title") or f"Chapter {i}" for i, c in enumerate(chs, 1)]
    return starts, titles, f"{snapped} of {len(chs) - 1} breaks snapped to pauses"
