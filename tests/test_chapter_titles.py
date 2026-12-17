"""Chapter titles that name no chapter (chapters.titles_say_nothing): every
one the book's title, maybe with a number. The audit reports them and --fill
takes Audible's list in their place. The titles come from a real library."""

from pathlib import Path

import pytest
from conftest import FakeMedia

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
