"""Chapter titles that name no chapter (chapters.titles_say_nothing): every
one the book's title, maybe with a number. The audit reports them and --fill
takes Audible's list in their place. The titles come from a real library."""

from pathlib import Path
from typing import Any

import pytest
from conftest import FakeMedia

from audiobook_to_m4b import chapters
from audiobook_to_m4b.chapters import titles_say_nothing
from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.library.fill import fill_targets


@pytest.mark.parametrize(
    ("titles", "book"),
    [
        (["Mastery (Unabridged)"] * 22, "Mastery"),
        ([f"Influencer-{n:03}.mp3" for n in range(1, 117)], "Influencer"),
        ([f"Forces of Nature (Unabridged) - {n:03}" for n in range(1, 44)], "Forces of Nature"),
        ([f"Sea of Tranquility - Part {n}" for n in range(1, 6)], "Sea of Tranquility"),
        ([f"The Order of Time_{n}" for n in range(1, 5)], "The Order of Time"),
        ([f"Titan (part {n} of 3)" for n in range(1, 4)], "Titan"),
        ([f"Replay {n:02}-37" for n in range(1, 38)], "Replay"),
    ],
)
def test_chapter_titles_that_name_nothing(titles: list[str], book: str):
    assert titles_say_nothing(titles, book)


@pytest.mark.parametrize(
    ("titles", "book"),
    [
        ([f"Chapter {n}" for n in range(1, 41)], "Dune"),  # often Audible's own
        (["Prologue", "Chapter 1", "Chapter 2", "Epilogue"], "Dune"),
        ([f"Dune - Part {n}" for n in range(1, 3)], "Dune"),  # too few to tell
        ([f"Arrakis {n}" for n in range(1, 5)], "Dune"),  # not the book's title
        ([f"Part {n}" for n in range(1, 5)], None),
        ([f"Chapter {n}" for n in range(1, 27)], "1984"),  # a title of numbers
        ([f"Chapter {n}" for n in range(1, 7)], "11.22.63"),
        (
            [f"Atlas Shrugged Part {p} Chapter {c}" for p in (1, 2, 3) for c in range(1, 11)],
            "Atlas Shrugged",
        ),
    ],
)
def test_chapter_titles_that_name_chapters(titles: list[str], book: str | None):
    assert not titles_say_nothing(titles, book)


def test_the_audit_reports_them_and_fill_takes_them(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    titles = ["Behave: The Biology of Humans (Unabridged)"] * 6
    fake_media(
        root / "Robert M. Sapolsky" / "Behave" / "Behave.m4b",
        codec="aac",
        duration=6 * 3600.0,
        tags={"album": "Behave", "artist": "Robert M. Sapolsky"},
        chapters=[(n * 3600.0, (n + 1) * 3600.0, t) for n, t in enumerate(titles)],
        cover=2400,
    )
    [b] = audit_library(root)
    [(_, detail)] = [p for p in b.problems if p[0] == "chapter-titles"]
    assert detail == "6 chapters, 'Behave: The Biology of Humans (Unabridged)' each"
    [f] = fill_targets([b], root, "chapters")
    assert f.chapters and not f.cover


def audible(*chapters: tuple[float, str]) -> dict[str, Any]:
    return {
        "brandIntroDurationMs": 0,
        "brandOutroDurationMs": 0,
        "runtimeLengthMs": 10_000_000,
        "chapters": [{"startOffsetMs": s * 1000, "title": t} for s, t in chapters],
    }


def place(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, Any], pauses: list[tuple[float, float]]
) -> list[float]:
    monkeypatch.setattr(chapters, "timeline_silences", lambda *_: [pauses])
    starts, _, _ = chapters.audible_chapter_starts(data, 10_000.0, [], [10_000.0])
    return starts


def test_a_break_moves_to_a_pause_nearby(monkeypatch: pytest.MonkeyPatch):
    data = audible((0, "Opening Credits"), (1000, "Chapter 1"))
    assert place(monkeypatch, data, [(1004.0, 1006.0)]) == [0.0, 1005.5]


def test_a_part_heading_keeps_its_own_seconds(monkeypatch: pytest.MonkeyPatch):
    """Mastery: "I. Discover Your Calling" is 3 s of Audible's list, then the
    chapter. With no pause found before the heading, both breaks used to land
    on the one after it, leaving a chapter 0 s long."""
    data = audible((0, "Introduction"), (3178.6, "I. Discover Your Calling"), (3181.6, "Chapter"))
    starts = place(monkeypatch, data, [(3180.6, 3181.5)])
    assert starts == [0.0, 3178.6, 3181.0]


def test_a_break_isnt_pulled_back_past_its_neighbour(monkeypatch: pytest.MonkeyPatch):
    """Die With Zero: the only pause near "Dedication" is the opening one, and
    snapping put it 14 s early, on top of "Opening Credits"."""
    data = audible((0, "Opening Credits"), (14.8, "Dedication"), (24.5, "Author's Note"))
    starts = place(monkeypatch, data, [(0.2, 0.7)])
    assert starts == [0.0, 14.8, 24.5]
