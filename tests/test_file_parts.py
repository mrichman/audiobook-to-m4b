"""One book in numbered .m4b files of one folder ('Dune, Part I.m4b' to 'Part
IV.m4b'): telling its parts from a series' books, what holds a join back,
and the joined book's title. The names come from a real library. Files are
described (fake_media): no FFmpeg."""

from pathlib import Path

import pytest
from conftest import FakeMedia, PatchAll, RunMain

from audiobook_to_m4b.library.audit import LibBook, audit_library
from audiobook_to_m4b.library.splits import chapter_files, find_file_parts, numbered_parts, roman
from audiobook_to_m4b.metadata import without_part
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import BookPlan, plan_book


@pytest.mark.parametrize(
    "stems",
    [
        ["Revelation Space, Part 1", "Revelation Space, Part 2"],
        ["Dune, Part I", "Dune, Part II", "Dune, Part III", "Dune, Part IV"],
        ["2002 - The Butlerian Jihad, Part I", "2002 - The Butlerian Jihad, Part II"],
        [
            "01 The Collected Stories (Volume II), Part 1",
            "02 The Collected Stories (Volume II), Part 2",
        ],
        [
            "The Silmarillion - Volume I",
            "The Silmarillion - Volume II",
            "The Silmarillion - Volume III",
        ],
        [f"7 Powers The Foundations of Business Strategy - {n:02}" for n in range(1, 15)],
        [f"Times Divide The Chronos Files, Book 3 (Unabridged) - {n:03}" for n in range(1, 27)],
        [
            "Sowell - A Personal Odyssey - 01 - Part 1 of 2",
            "Sowell - A Personal Odyssey - 02 - Part 2 of 2",
        ],
        ["Mastery, Part 2", "Mastery, Part 1"],  # in any order
    ],
)
def test_parts_of_one_book(stems: list[str]):
    nums = numbered_parts(stems)
    assert nums is not None and sorted(nums) == list(range(1, len(stems) + 1))


@pytest.mark.parametrize(
    "stems",
    [
        ["01. Paul of Dune", "02. The Winds of Dune"],  # a series: the words differ
        ["01. House Atreides", "02. House Harkonnen", "03. House Corrino"],
        ["1. Critical Business Skills- Strategy", "2. Critical Business Skills- Operations"],
        ["Race and Culture - 01 - Preface", "Race and Culture - 02 - Ch. 1, A World View"],
        ["Robert Greene - The Art of Seduction", "Robert Greene - The Art of Seduction-1"],
        ["Dune, Part 1", "Dune, Part 3"],  # one missing
        ["Dune, Part 2", "Dune, Part 3"],  # no first
        ["Dune, Part 1", "Dune, Part 1"],
        ["Book 1, Part 1", "Book 2, Part 2", "Book 3, Part 1"],  # numbers out of step
        ["Dune, Part 1"],
        ["Atlas", "Atlas, Part 2"],
    ],
)
def test_not_parts_of_one_book(stems: list[str]):
    assert numbered_parts(stems) is None


def test_roman_numerals():
    assert [roman(s) for s in ("i", "IV", "ix", "XIV", "xl", "C")] == [1, 4, 9, 14, 40, 100]


@pytest.mark.parametrize(
    ("title", "base"),
    [
        ("Revelation Space, Part 1", "Revelation Space"),
        ("Dune, Part III", "Dune"),
        ("The Silmarillion - Volume II", "The Silmarillion"),
        ("Atlas Shrugged (Part 2 of 5)", "Atlas Shrugged"),
        ("The Collected Stories - Vol III, Part 1", "The Collected Stories - Vol III"),  # once
        ("I, Robot", "I, Robot"),
        ("Part 1 of 2", "Part 1 of 2"),  # nothing would be left
        ("Legends of Dune 01 - The Butlerian Jihad", "Legends of Dune 01 - The Butlerian Jihad"),
    ],
)
def test_without_part(title: str, base: str):
    assert without_part(title, roman=True) == base


def test_roman_numerals_stay_unless_asked():
    assert without_part("The Collected Stories - Vol III") == "The Collected Stories - Vol III"
    assert without_part("Long Road CD2") == "Long Road"


def book_in_parts(
    fake_media: FakeMedia,
    folder: Path,
    names: list[str],
    *,
    durations: list[float] | None = None,
    **kw: object,
) -> None:
    for i, name in enumerate(names):
        album = str(kw.get("album", "Dune"))
        tags = {"album": album, "artist": "Frank Herbert", "title": Path(name).stem}
        tags |= {k: str(v) for k, v in kw.items() if k not in ("album", "codec", "rate")}
        fake_media(
            folder / name,
            codec=str(kw.get("codec", "aac")),
            rate=int(str(kw.get("rate", 44100))),
            duration=(durations or [3600.0 + i] * len(names))[i],
            tags=tags,
        )


def audited(root: Path, force: bool = False) -> LibBook:
    [b] = audit_library(root)
    find_file_parts([b], force=force)
    return b


DUNE = ["Dune, Part I.m4b", "Dune, Part II.m4b", "Dune, Part III.m4b"]


def test_the_audit_marks_parts_for_fix_all(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    book_in_parts(fake_media, root / "Frank Herbert" / "Dune", DUNE)
    b = audited(root)
    [(_, detail)] = [p for p in b.problems if p[0] == "parts"]
    assert detail == "3 files, Dune, Part I.m4b to Dune, Part III.m4b"
    assert not b.has("several-books")
    assert b.fixable("all") and not b.fixable("safe")
    assert [f.name for g in b.groups for f in g.files] == DUNE


def test_a_series_in_one_folder_is_left_alone(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Brian Herbert" / "Heroes of Dune"
    for name in ("01. Paul of Dune.m4b", "02. The Winds of Dune.m4b"):
        fake_media(
            folder / name, codec="aac", tags={"album": "Heroes of Dune", "title": name[4:-4]}
        )
    b = audited(root)
    assert not b.has("parts") and not b.fixable("all")


def test_parts_of_different_editions_wait_for_force(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE[:2])
    fake_media(folder / DUNE[2], codec="aac", rate=22050, tags={"album": "Dune"})
    b = audited(root)
    [(_, detail)] = [p for p in b.problems if p[0] == "parts"]
    assert "not joined: the parts may be different editions" in detail and "--force" in detail
    assert not b.fixable("all")

    b = audited(root, force=True)
    [(_, detail)] = [p for p in b.problems if p[0] == "parts"]
    assert "joining despite" in detail and b.fixable("all")


def test_parts_in_different_formats_are_never_joined(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE[:2])
    fake_media(folder / DUNE[2], codec="alac", tags={"album": "Dune", "artist": "Frank Herbert"})
    b = audited(root, force=True)
    [(_, detail)] = [p for p in b.problems if p[0] == "parts"]
    assert "different audio (aac, alac)" in detail and not b.fixable("all")


def test_copies_of_one_part_are_never_joined(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE[:2], durations=[3600.0, 3600.0])
    b = audited(root, force=True)
    [(_, detail)] = [p for p in b.problems if p[0] == "parts"]
    assert "copies?" in detail and not b.fixable("all")


def test_parts_cut_to_one_length_are_not_copies(fake_media: FakeMedia, tmp_path: Path):
    """A splitter cutting every 5¼ hours: the same length, not the same size."""
    root = tmp_path / "Audiobooks"
    folder = root / "Stephen King" / "11.22.63"
    names = [f"11.22.63 Part {n}.m4a" for n in (1, 2, 3)]
    book_in_parts(
        fake_media, folder, names, durations=[18900.23, 18900.23, 15940.7], album="11/22/63"
    )
    for n, name in enumerate(names):
        (folder / name).write_bytes(b"x" * (100 + n))
    assert audited(root).fixable("all")


def test_parts_beside_other_audio_are_left_alone(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE[:2])
    fake_media(folder / "Bonus.mp3")
    b = audited(root)
    assert not b.has("parts")


def test_dry_run_counts_the_join_and_changes_nothing(
    fake_media: FakeMedia, tmp_path: Path, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE)
    assert run_main(str(root), "--audit", "--fix", "all", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "One book in numbered .m4b files" in out
    assert "--fix all would rebuild 1 book(s) as one .m4b each, in place, needing about 0 GB" in out
    assert sorted(p.name for p in folder.iterdir()) == sorted(DUNE)


def test_fix_all_builds_one_book_named_without_a_part(
    fake_media: FakeMedia, tmp_path: Path, run_main: RunMain, patch_all: PatchAll
):
    root = tmp_path / "Audiobooks"
    folder = root / "Frank Herbert" / "Dune"
    book_in_parts(fake_media, folder, DUNE)
    built: list[BookPlan] = []
    patch_all("build_book", lambda plan, args: built.append(plan) or 0)
    assert run_main(str(root), "--audit", "--fix", "all") == 0
    [plan] = built
    assert plan.output == folder / "Dune.m4b"
    assert plan.meta["title"] == "Dune"
    assert [t.path.name for t in plan.tracks] == DUNE


@pytest.mark.parametrize(
    ("albums", "title"),
    [
        (["Dune, Part I", "Dune, Part II"], "Dune"),  # each part's album has its number
        (["The Collected Stories - Vol III"] * 2, "The Collected Stories - Vol III"),  # the book's
        (["Revelation Space, Part 1", "Revelation Space, Part 2"], "Revelation Space"),
    ],
)
def test_the_joined_title_drops_only_a_number_that_counts_parts(
    fake_media: FakeMedia,
    tmp_path: Path,
    run_main: RunMain,
    patch_all: PatchAll,
    albums: list[str],
    title: str,
):
    root = tmp_path / "Audiobooks"
    folder = root / "Arthur C. Clarke" / "Stories"
    for n, album in enumerate(albums, 1):
        tags = {"album": album, "artist": "Arthur C. Clarke"}
        fake_media(
            folder / f"0{n} Stories, Part {n}.m4b", codec="aac", duration=3600.0 + n, tags=tags
        )
    built: list[BookPlan] = []
    patch_all("build_book", lambda plan, args: built.append(plan) or 0)
    assert run_main(str(root), "--audit", "--fix", "all") == 0
    assert [p.meta["title"] for p in built] == [title]


def test_a_joined_book_never_takes_a_parts_name(
    fake_media: FakeMedia,
    tmp_path: Path,
    run_main: RunMain,
    patch_all: PatchAll,
    capsys: pytest.CaptureFixture[str],
):
    """Parts '1.m4b' and '2.m4b' of an album called '1': the book would be
    written over its own first part."""
    root = tmp_path / "Audiobooks"
    folder = root / "Ann Lee" / "1"
    for n in (1, 2):
        fake_media(folder / f"{n}.m4b", codec="aac", duration=3600.0 + n, tags={"album": "1"})
    built: list[BookPlan] = []
    patch_all("build_book", lambda plan, args: built.append(plan) or 0)
    assert run_main(str(root), "--audit", "--fix", "all") == 1
    assert not built
    assert "would be named 1.m4b, like one of its parts" in capsys.readouterr().err


SOWELL = "Thomas Sowell (Robertson Dean) - Migrations And Cultures"
SOWELL_CHAPTERS = [
    f"{SOWELL} - 01 - Introduction & Preface",
    f"{SOWELL} - 02 - Ch. 1. Migration Patterns",
    f"{SOWELL} - 03 - Ch. 2. Germans around the World",
    f"{SOWELL} - 04 - End credits",
]


@pytest.mark.parametrize(
    ("stems", "album"),
    [
        (SOWELL_CHAPTERS, "Migrations And Cultures: A World View"),
        (SOWELL_CHAPTERS[::-1], "Migrations And Cultures: A World View"),
        (
            ["Race and Culture - 01 - Preface", "Race and Culture - 02 - Ch. 1, A World View"],
            "Race and Culture: A World View",
        ),
    ],
)
def test_chapters_of_one_book(stems: list[str], album: str):
    nums = chapter_files(stems, album)
    assert nums is not None and sorted(nums) == list(range(1, len(stems) + 1))


@pytest.mark.parametrize(
    ("stems", "album"),
    [
        # A series or a set of courses: the number comes first, nothing names the album.
        (["01. House Atreides", "02. House Harkonnen", "03. House Corrino"], "Prelude to Dune"),
        (["01. Paul of Dune", "02. The Winds of Dune"], "Heroes of Dune"),
        (
            ["1. Critical Business Skills- Strategy", "2. Critical Business Skills- Operations"],
            "Critical Business Skills for Success (TGC)",
        ),
        # The name in front isn't the album's.
        (SOWELL_CHAPTERS, "Conquests And Cultures: An International History"),
        (SOWELL_CHAPTERS, None),
        (SOWELL_CHAPTERS[:2] + SOWELL_CHAPTERS[3:], "Migrations And Cultures"),  # 3 missing
        (
            ["Robert Greene - The Art of Seduction", "Robert Greene - The Art of Seduction-1"],
            "The Art of Seduction",
        ),
    ],
)
def test_not_chapters_of_one_book(stems: list[str], album: str | None):
    assert chapter_files(stems, album) is None


def test_the_audit_joins_a_book_kept_as_chapter_files(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    folder = root / "Thomas Sowell" / "Migrations And Cultures"
    album = "Migrations And Cultures: A World View"
    for n, stem in enumerate(SOWELL_CHAPTERS, 1):
        tags = {
            "album": album,
            "artist": "Thomas Sowell",
            "title": stem.split(" - ")[-1],
            "track": str(n),
        }
        fake_media(
            folder / f"{stem}.m4b",
            codec="aac",
            rate=22050,
            channels=1,
            duration=600.0 * n,
            tags=tags,
        )
    b = audited(root)
    assert b.has("parts") and b.fixable("all")
    assert [f.name for g in b.groups for f in g.files] == [f"{s}.m4b" for s in SOWELL_CHAPTERS]


def test_a_chapter_the_split_cut_in_two_is_one_chapter(fake_media: FakeMedia, tmp_path: Path):
    """Revelation Space: Part 13 runs from 10:57:37 in the first file into the
    second, which starts with the rest of it under the same title."""
    folder = tmp_path / "Alastair Reynolds" / "Revelation Space"
    one = [
        (0.0, 39457.0, "Revelation Space - Part 12"),
        (39457.0, 39982.6, "Revelation Space - Part 13"),
    ]
    two = [
        (0.0, 2062.0, "Revelation Space - Part 13"),
        (2062.0, 39982.6, "Revelation Space - Part 14"),
    ]
    for n, chapters in ((1, one), (2, two)):
        fake_media(
            folder / f"Revelation Space, Part {n}.m4b",
            codec="aac",
            duration=39982.6,
            chapters=chapters,
            tags={"album": "Revelation Space"},
        )
    args = parse_args([str(folder), "--config", str(tmp_path / "none.toml"), "-n"])
    plan = plan_book(folder, args)
    assert [(round(s), t) for s, _, t in plan.chapters] == [
        (0, "Revelation Space - Part 12"),
        (39457, "Revelation Space - Part 13"),
        (42045, "Revelation Space - Part 14"),
    ]


def test_chapters_named_differently_at_a_file_boundary_stay_apart(
    fake_media: FakeMedia, tmp_path: Path
):
    folder = tmp_path / "Ann Lee" / "Spoken"
    for n in (1, 2):
        fake_media(
            folder / f"Spoken, Part {n}.m4b",
            codec="aac",
            duration=3600.0,
            chapters=[(0.0, 1800.0, f"Act {2 * n - 1}"), (1800.0, 3600.0, f"Act {2 * n}")],
        )
    args = parse_args([str(folder), "--config", str(tmp_path / "none.toml"), "-n"])
    assert [t for _, _, t in plan_book(folder, args).chapters] == [
        "Act 1",
        "Act 2",
        "Act 3",
        "Act 4",
    ]


def test_a_title_every_chapter_shares_says_nothing_about_a_cut(
    fake_media: FakeMedia, tmp_path: Path
):
    """Mastery: all 22 chapters are 'Mastery (Unabridged)'; the second file's
    first is a chapter of its own."""
    folder = tmp_path / "Robert Greene" / "Mastery"
    same = "Mastery (Unabridged)"
    for n in (1, 2):
        fake_media(
            folder / f"Mastery, Part {n}.m4b",
            codec="aac",
            duration=3600.0,
            chapters=[(0.0, 1800.0, same), (1800.0, 3600.0, same)],
        )
    args = parse_args([str(folder), "--config", str(tmp_path / "none.toml"), "-n"])
    assert [round(s) for s, _, _ in plan_book(folder, args).chapters] == [0, 1800, 3600, 5400]
