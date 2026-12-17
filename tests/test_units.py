"""Pure-function tests: no audio, no network."""

import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import pytest
from conftest import PatchAll, make_options

from audiobook_to_m4b.audible import (
    Lookup,
    apply_lookup,
    cached_search,
    edition_authors,
    largest_image,
    lookup_online,
    same_edition,
    same_work,
    strip_blurbs,
)
from audiobook_to_m4b.chapters import merge_starts
from audiobook_to_m4b.gutenberg import HEADING_RE, parse_text_chapters
from audiobook_to_m4b.library.audit import Group, LibBook, title_junk
from audiobook_to_m4b.library.fill import (
    GENERIC_TITLE_RE,
    Fill,
    _apply_fill,
    edition_elsewhere,
    fill_targets,
    find_edition,
    image_px,
    library_titles,
    numerals_as_digits,
)
from audiobook_to_m4b.metadata import SERIES_RE, author_sort, clean_title, sort_title
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import output_for
from audiobook_to_m4b.transcribe import (
    Clip,
    Credits,
    SpokenHeading,
    Word,
    number_headings,
    parse_credits,
    parse_spoken_heading,
    smart_title,
    spoken_number,
)
from audiobook_to_m4b.util import is_collection, safe_name, tags_of, without_collection

# A Fill's book, where the code under test never looks at it.
NO_BOOK = LibBook(folder=Path("/nowhere"), files=[], depth=2)


def test_heading_regex():
    text = (
        "CHAPTER IV.\nThe Ape-Child\n\nChapter 12: Man's Reason\n"
        "Chapter Twenty-One\nthe chapter ended\nCHAPTER\nchapter 3\n"
    )
    found = [h.group(1) for h in HEADING_RE.finditer(text)]
    assert found == ["IV", "12", "Twenty-One"]


def test_series_regex():
    for text, name, part in [
        ("Series: Tarzan #1", "Tarzan", "1"),
        ("Series: The Expanse, Book 3.", "The Expanse", "3"),
        ("Series: Discworld", "Discworld", None),
    ]:
        g = SERIES_RE.search(text)
        assert g
        assert (g.group("name").strip(" ,"), g.group("part")) == (name, part)


def test_parse_text_chapters_skips_table_of_contents():
    body = "word " * 50
    text = (
        "*** START OF THE PROJECT GUTENBERG EBOOK X ***\nContents\n"
        "Chapter I Out to Sea\nChapter II The Savage Home\n\n"
        f"CHAPTER I\nOut to Sea\n\n{body}\nCHAPTER II\nThe Savage Home\n\n{body * 2}\n"
        "*** END OF THE PROJECT GUTENBERG EBOOK X ***\nChapter IX license"
    )
    titles, words = parse_text_chapters(text)
    assert titles == ["Out to Sea", "The Savage Home"]
    assert words[1] > words[0] >= 50


@pytest.mark.parametrize(
    ("title", "clean"),
    [
        ("Saturn Run (Unabridged)", "Saturn Run"),
        ("Culture 09 - The Hydrogen Sonata (62kbps)", "Culture 09 - The Hydrogen Sonata"),
        ("Excession (128kbps)", "Excession"),
        ("Matter [64k] (Unabridged)", "Matter"),
        (
            "Legends of Dune 01 - Dune:; The Butlerian Jihad",
            "Legends of Dune 01 - Dune: The Butlerian Jihad",
        ),
        (
            "Legends of Dune 02 - Dune; The Machine Crusade",
            "Legends of Dune 02 - Dune; The Machine Crusade",
        ),
        ("Fahrenheit 451", "Fahrenheit 451"),
        ("The 100k Club", "The 100k Club"),
        ("(62kbps)", "(62kbps)"),
        ("Dune [Abridged]", "Dune"),
        ("Book - Unabridged", "Book"),
        ("Unabridged", "Unabridged"),
        ("The Unabridged Life", "The Unabridged Life"),
    ],
)
def test_clean_title(title: str, clean: str):
    assert clean_title(title) == clean


@pytest.mark.parametrize(
    ("title", "clean"),
    [
        ("Captain's Glory - Abridged", "Captain's Glory - Abridged"),
        ("Dune [Abridged]", "Dune [Abridged]"),
        ("Atomic Habits (Unabridged)", "Atomic Habits"),
        ("Matter (128kbps) - Unabridged", "Matter"),
    ],
)
def test_a_title_to_write_keeps_abridged(title: str, clean: str):
    assert clean_title(title, abridged=False) == clean


@pytest.mark.parametrize(
    ("author", "key"),
    [
        ("Edgar Rice Burroughs", "Burroughs, Edgar Rice"),
        ("John Sandford, Ctein", "Sandford, John"),
        ("Martin Luther King Jr.", "King Jr., Martin Luther"),
        ("Ctein", "Ctein"),
    ],
)
def test_author_sort(author: str, key: str):
    assert author_sort(author) == key


def test_sort_title():
    assert sort_title("The Martian") == "Martian"
    assert sort_title("A Wizard of Earthsea") == "Wizard of Earthsea"
    assert sort_title("Theory of X") == "Theory of X"


def test_smart_title():
    assert smart_title("AT THE MERCY OF THE JUNGLE") == "At the Mercy of the Jungle"
    assert smart_title("the call of the primitive") == "The Call of the Primitive"
    assert smart_title("McDonald in the woods") == "McDonald in the Woods"


@pytest.mark.parametrize(
    ("tokens", "value"),
    [
        (["4"], 4),
        (["xxviii"], 28),
        (["twenty-eight"], 28),
        (["twenty", "eight"], 28),
        (["fifteen"], 15),
        (["ninety"], 90),
        (["the"], None),
    ],
)
def test_spoken_number(tokens: list[str], value: int | None):
    assert spoken_number(tokens)[0] == value


def clip(spec: str, pauses: Sequence[tuple[float, float]] = ()) -> Clip:
    """'Chapter@0.0-0.5 16.@0.5-1.0 ...' -> Clip."""
    words: list[Word] = []
    for item in spec.split():
        text, _, span = item.rpartition("@")
        a, b = span.split("-")
        words.append(Word(text.replace("_", " "), float(a), float(b)))
    return Clip(words, [" ".join(w.text for w in words)], list(pauses))


def test_spoken_heading_ends_at_pause():
    # Whisper stretched "Several" over the pause; the audio shows it.
    c = clip(
        "Chapter@0.9-1.4 16.@1.4-1.9 Most@2.2-2.5 Remarkable@2.56-3.22 "
        "Several@3.22-4.54 days@4.6-4.9",
        [(0, 0.92), (3.45, 4.42)],
    )
    h = parse_spoken_heading(c)
    assert h and h.text() == "Chapter 16: Most Remarkable"


def test_spoken_heading_sentence_end_and_prologue():
    c = clip("Prologue.@0.5-1.0 The@1.2-1.3 Ship.@1.3-1.6 It@2.4-2.5 was@2.5-2.6")
    assert (h := parse_spoken_heading(c)) and h.text() == "Prologue: The Ship"


def test_spoken_heading_requires_start_of_clip():
    c = clip(
        "He@0-0.2 read@0.2-0.4 the@0.4-0.5 last@0.5-0.7 sentence@0.7-0.9 of@1-1.1 "
        "chapter@1.1-1.4 five@1.4-1.6 and@1.6-1.8"
    )
    assert parse_spoken_heading(c) is None
    # ...except in the first chapter, after the opening credits.
    assert (h := parse_spoken_heading(c, anywhere=True)) and h.number == 5


def test_number_headings_fixes_slips_and_recovers_bare_numbers():
    heads: list[SpokenHeading | None] = []
    clips: list[Clip] = []
    for i in range(1, 9):
        if i == 5:  # Whisper dropped "Chapter"
            c = clip(f"{i}.@0.5-0.9 The@1.2-1.4 Apes@1.4-1.8 In@3.0-3.2", [(1.9, 2.8)])
            heads.append(None)
        elif i == 8:  # misheard number
            c = clip("Chapter@0-0.5 three.@0.5-0.9 End.@1.0-1.3")
            heads.append(SpokenHeading("Chapter", 3, "End"))
        else:
            c = clip("x@0-1")
            heads.append(SpokenHeading("Chapter", i, f"T{i}"))
        clips.append(c)
    titles, summary = number_headings(heads, clips)
    assert titles[4] == "Chapter 5: The Apes"
    assert titles[7] == "Chapter 8: End"
    assert "1 misheard" in summary and "out of order" not in summary


def test_parse_credits():
    text = (
        "Tarzan of the Apes, by Edgar Rice Burroughs, narrated by Shelley Frick. This "
        "unabridged audiobook was produced in year 2001 by Tantor Media Incorporated, "
        "which holds the copyright."
    )
    c = parse_credits(text)
    assert (c.narrator, c.publisher, c.year) == (
        "Shelley Frick",
        "Tantor Media Incorporated",
        "2001",
    )
    assert parse_credits("Blackstone Audio presents Dune.").publisher == "Blackstone Audio"


TANTOR = {
    "asin": "B002V5B7TK",
    "title": "Tarzan of the Apes",
    "runtime_length_min": 512,
    "publisher_name": "Tantor Audio",
    "narrators": [{"name": "Shelly Frasier"}],
    "authors": [{"name": "Edgar Rice Burroughs"}],
}
BIM = {
    "asin": "B0XX",
    "title": "Tarzan of the Apes",
    "runtime_length_min": 488,
    "publisher_name": "Books In Motion",
    "narrators": [{"name": "David Sharp"}],
    "authors": [{"name": "Edgar Rice Burroughs"}],
}


def test_same_edition_needs_runtime():
    # Tags say Books In Motion, but the recording is 515 minutes long.
    assert same_edition(BIM, "Books In Motion", None, 515) is None
    assert same_edition(BIM, "Books In Motion", None, 489) == "publisher in tags matches"
    assert same_edition(TANTOR, "Tantor Media", None, 515) == "publisher in tags matches"


def test_credits_pick_the_edition(patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch):
    patch_all("audible_get", lambda *a: {"products": [BIM, TANTOR]})
    meta = {"title": "Tarzan of the Apes", "artist": "Burroughs"}
    extra = {"publisher": "Books In Motion"}
    args = make_options(asin=None, region="us")
    credits = Credits(narrator="Shelley Frick", publisher="Tantor Media Incorporated")
    lk = lookup_online(args, meta, extra, 515, credits)
    assert lk.edition is TANTOR and lk.authoritative
    changed = apply_lookup(lk, meta, extra, set(), {})
    assert extra["publisher"] == "Tantor Audio" and extra["narrator"] == "Shelly Frasier"
    assert meta["artist"] == "Edgar Rice Burroughs"
    assert {"author", "narrator", "publisher"} <= set(changed)


def test_unconfirmed_edition_fills_book_facts_only(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch
):
    patch_all("audible_get", lambda *a: {"products": [BIM, TANTOR]})
    patch_all("choose_edition", lambda *a: None)
    meta = {"title": "Tarzan of the Apes", "artist": "Burroughs"}
    args = make_options(asin=None, region="us")
    lk = lookup_online(args, meta, {}, 400, None)
    assert lk.edition is None and lk.work is not None


def test_merge_starts():
    assert merge_starts([0, 5, 30, 31, 95], 100) == [0, 30]
    assert merge_starts([0, 50], 100) == [0, 50]


def test_largest_image():
    assert largest_image({"product_images": {"500": "a", "2400": "c", "1024": "b"}}) == "c"


def test_config_file_sets_defaults(tmp_path: Path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('region = "uk"\nreport = true\nwhisper-model = "small.en"\nbogus = 1\n')
    args = parse_args(["x", "--config", str(cfg)])
    assert (args.region, args.report, args.whisper_model) == ("uk", True, "small.en")
    # The command line beats the config file.
    assert parse_args(["x", "--config", str(cfg), "--region", "ca"]).region == "ca"


def test_output_layout_abs(tmp_path: Path):
    args = parse_args(
        ["x", "--config", "/nonexistent", "--output-dir", str(tmp_path), "--layout", "abs"]
    )
    meta = {"title": "Saturn Run", "artist": "John Sandford, Ctein"}
    out, _ = output_for(tmp_path, meta, {"series": "A/B"}, args)
    assert out == tmp_path / "John Sandford, Ctein" / "A-B" / "Saturn Run" / "Saturn Run.m4b"
    assert output_for(tmp_path, meta, {}, args)[0].parent.name == "Saturn Run"


def test_strip_blurbs():
    text = (
        "“Fans of Lucas Davenport will eat this up.” --Stephen King\n\n"
        '"A triumph." — The Times\nFor fans of THE MARTIAN, a thriller.'
    )
    assert strip_blurbs(text) == "For fans of THE MARTIAN, a thriller."
    keep = '"Space objects do not decelerate," she said. Spaceships do.'
    assert strip_blurbs(keep) == keep


def test_local_description_beats_confirmed_edition():
    local = "For fans of The Martian, a thriller of the future. " * 5
    meta = {"title": "Saturn Run", "artist": "John Sandford", "description": local}
    e = {"asin": "B1", "publisher_summary": "<p>“Great.” --Someone</p><p>Other text.</p>"}
    lk = Lookup(work=e, edition=e, reason="--asin", authoritative=True)
    apply_lookup(lk, meta, {}, set(), {})
    assert meta["description"] == local
    meta["description"] = "Short."
    apply_lookup(lk, meta, {}, set(), {})
    assert meta["description"] == "Other text."


def test_safe_name():
    assert safe_name("She: A History of Adventure") == "She - A History of Adventure"
    assert safe_name("A/B? C") == "A-B- C"


def test_placeholder_tags_are_ignored():
    info = {
        "format": {
            "tags": {
                "album": "Unknown album (05/09/2016 09:37:38)",
                "artist": "Unknown Artist",
                "title": "Track 1",
                "creation_time": "2016-09-05T08:38:32Z",
            }
        }
    }
    tags = tags_of(info)
    assert "album" not in tags and "artist" not in tags and tags["title"] == "Track 1"


@pytest.mark.parametrize(
    ("title", "author", "clean"),
    [
        (
            "12 - Do Androids Dream of Electric Sheep? - Philip K. Dick - 1968",
            "Philip K. Dick",
            "Do Androids Dream of Electric Sheep?",
        ),
        (
            "29 - The Man in the High Castle - Philip K.Dick - 1962",
            "Philip K. Dick",
            "The Man in the High Castle",
        ),
        (
            "45 - Time Enough for Love - Robert Heinlein - 1973",
            "Robert A. Heinlein",
            "Time Enough for Love",
        ),
        (
            "08 - 2001 - A Space Odyssey - Arthur C. Clarke - 1968",
            "Arthur C. Clarke",
            "2001 - A Space Odyssey",
        ),
        (
            "1983 - The Robots of Dawn (Askey) 64k 14.23.13 {399mb}",
            "Isaac Asimov",
            "The Robots of Dawn (Askey)",
        ),
        ("43.40 {641mb}", "Isaac Asimov", "FOLDER"),
        ("01. Kenobi", "", "Kenobi"),
        (
            "2 - The Churn (novella)(narrated by Erik Davies)",
            "James S. A. Corey",
            "The Churn (novella)",
        ),
        (
            "J.N. Chaney, Terry Maggert - Backyard Starship 10 - Severed Ties [72kvbr44hzM4].m4b",
            "J.N. Chaney",
            "J.N. Chaney, Terry Maggert - Backyard Starship 10 - Severed Ties",
        ),
    ],
)
def test_title_junk_suggests_the_clean_title(title: str, author: str, clean: str):
    assert title_junk(title, author, "FOLDER") == clean


@pytest.mark.parametrize(
    "title",
    [
        "2001 - A Space Odyssey",
        "1984",
        "The 4-Hour Workweek",
        "4-Hour Body",
        "12 Rules for Life",
        "20,000 Leagues Under the Sea",
        "Dune",
        "Steve Jobs",
        "Dune - Herbert's Legacy",
        "11.22.63",
        "The Wild Girls Plus...",
        "The Productivity Project [Unabridged]",
        "A History of England, Volume 2: The Tudors and the Stuarts: 1485 - 1688",
    ],
)
def test_title_junk_leaves_real_titles(title: str):
    assert title_junk(title, "Frank Herbert", "FOLDER") is None


def test_collection_helpers(patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch):
    patch_all("COLLECTIONS", {"star wars"})
    assert is_collection("Star Wars") and is_collection(" star wars ")
    assert not is_collection("Star Trek") and not is_collection(None)
    assert without_collection("Star Wars: Kenobi") == ["Kenobi"]
    assert without_collection("Rogue Planet: Star Wars Legends") == ["Rogue Planet"]
    assert without_collection("Catalyst (Star Wars)") == ["Catalyst"]
    assert without_collection("Dune: House Atreides") == []
    p = {"title": "Star Wars: Kenobi", "authors": [{"name": "John Jackson Miller"}]}
    assert same_work(p, "Kenobi", "")  # a collection's book: no author to match
    assert not same_work(p, "Kenobi", "Frank Herbert")


def test_edition_authors():
    p = {"authors": [{"name": "Christie Golden"}, {"name": "Katie Lucas - introduction"}]}
    assert edition_authors(p) == ["Christie Golden"]
    many = {"authors": [{"name": f"Writer {i}"} for i in range(9)]}
    assert edition_authors(many) == ["Various Authors"]


def test_fill_confirms_a_collection_book_by_running_time(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch
):
    patch_all("COLLECTIONS", {"star wars"})
    kenobi = {
        "asin": "B1",
        "title": "Star Wars: Kenobi",
        "runtime_length_min": 816,
        "authors": [{"name": "John Jackson Miller"}],
    }
    other = {
        "asin": "B2",
        "title": "Kenobi",
        "runtime_length_min": 30,
        "authors": [{"name": "Someone Else"}],
    }
    patch_all("cached_search", lambda region, title, author: [other, kenobi])
    f = Fill(
        book=NO_BOOK,
        file=None,
        titles=["kenobi"],
        authors=[],
        seconds=816 * 60,
        chapters=False,
        cover=False,
        author=True,
        collection="Star Wars",
    )
    find_edition(f, "us")
    assert f.edition is kenobi
    f = Fill(
        book=NO_BOOK,
        file=None,
        titles=["kenobi"],
        authors=[],
        seconds=400 * 60,
        chapters=False,
        cover=False,
        author=True,
        collection="Star Wars",
    )
    find_edition(f, "us")
    assert f.edition is None  # no edition this long: the author isn't guessed


def test_fill_collection_match_is_exact_and_needs_an_author(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch
):
    patch_all("COLLECTIONS", {"star trek"})
    alien = {
        "asin": "B1",
        "title": "Alien",
        "subtitle": "The Official Movie Novelization",
        "runtime_length_min": 540,
        "authors": [{"name": "Alan Dean Foster"}],
    }
    podcast: dict[str, Any] = {
        "asin": "B2",
        "title": "EP 655: AGILINK's Robot Masters",
        "runtime_length_min": 17,
        "authors": [],
    }
    patch_all("cached_search", lambda region, title, author: [alien, podcast])
    for titles, minutes in (
        (["star trek into darkness novelization", "novelization"], 540),
        (["robot masters"], 17),
    ):
        f = Fill(
            book=NO_BOOK,
            file=None,
            titles=titles,
            authors=[],
            seconds=minutes * 60,
            chapters=False,
            cover=False,
            author=True,
            collection="Star Trek",
        )
        find_edition(f, "us")
        assert f.edition is None


def test_refused_chapters_still_fill_cover_and_author(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    def refuse(f: object, region: str) -> NoReturn:
        raise LookupError("only 0 of 3 breaks snapped to pauses: probably not the same recording")

    calls: list[tuple[Any, ...]] = []
    patch_all("fill_chapters", refuse)
    patch_all("http_get", lambda url, timeout=30: b"\xff\xd8\xffjpeg")
    patch_all("image_px", lambda data: 2400)
    patch_all("rewrite_mp4", lambda *a: calls.append(a))
    edition = {
        "asin": "B1",
        "product_images": {"2400": "https://x/2400.jpg"},
        "authors": [{"name": "Michael Jan Friedman"}],
    }
    book = tmp_path / "Kahless.m4b"
    args = make_options(region="us")
    f = Fill(
        book=NO_BOOK,
        file=book,
        titles=["kahless"],
        authors=[],
        seconds=9300,
        chapters=True,
        cover=True,
        author=True,
        collection="Star Trek",
        edition=edition,
        audible={"chapters": []},
    )
    assert _apply_fill(f, tmp_path, args) == book
    _, chapters, cover, tags = calls[0]
    assert chapters is None and cover.startswith(b"\xff\xd8")
    assert tags["\xa9ART"] == ["Michael Jan Friedman"]
    # Chapters were all it wanted: the refusal stands.
    f = Fill(
        book=NO_BOOK,
        file=book,
        titles=["kahless"],
        authors=[],
        seconds=9300,
        chapters=True,
        cover=False,
        edition=edition,
        audible={"chapters": []},
    )
    with pytest.raises(LookupError):
        _apply_fill(f, tmp_path, args)


@pytest.mark.ffmpeg
def test_fill_keeps_a_cover_audible_has_no_better(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import subprocess

    small = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=500x500",
            "-frames:v",
            "1",
            "-f",
            "image2",
            "-c:v",
            "mjpeg",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    assert image_px(small) == 500
    patch_all("http_get", lambda url, timeout=30: small)
    calls: list[tuple[Any, ...]] = []
    patch_all("rewrite_mp4", lambda *a: calls.append(a))
    edition: dict[str, Any] = {
        "asin": "B1",
        "product_images": {"2400": "https://x/2400.jpg"},
        "authors": [],
    }
    f = Fill(
        book=NO_BOOK,
        file=tmp_path / "Sarek.m4b",
        titles=["sarek"],
        authors=[],
        seconds=10800,
        chapters=False,
        cover=True,
        have_px=500,
        edition=edition,
    )
    assert _apply_fill(f, tmp_path, make_options(region="us")) is None
    assert calls == [] and f.cover is False  # Audiobookshelf isn't sent it either


@pytest.mark.parametrize(
    "key, digits",
    [
        ("star trek v the final frontier", "star trek 5 the final frontier"),
        ("star trek ii the wrath of khan", "star trek 2 the wrath of khan"),
        ("rocky iv", "rocky 4"),
        ("chapter xix", "chapter 19"),
        ("i q", "i q"),
        ("civil war", "civil war"),
        ("vivid mix", "vivid mix"),
    ],
)
def test_numerals_as_digits(key: str, digits: str):
    assert numerals_as_digits(key) == digits


def test_fill_refuses_an_edition_another_book_is_named_for(tmp_path: Path):
    """Diane Carey's 'Final Frontier' and the 'Star Trek V' novelization run
    about 90 minutes each: Audible's 'Star Trek 5: the Final Frontier' is the
    second one's, whatever the running time says."""
    root = tmp_path / "Star Trek"
    carey, dillard = root / "07 - Final Frontier", root / "10 - Star Trek V - The Final Frontier"
    books: list[LibBook] = []
    for d, title in ((carey, "Final Frontier"), (dillard, "Star Trek V - The Final Frontier")):
        f = d / f"{title}.m4b"
        books.append(
            LibBook(
                folder=d,
                files=[f],
                depth=2,
                groups=[Group(title, None, [f])],
                info={f: {"album": title, "title": title}},
            )
        )
    titles = library_titles(books)
    st5 = {"asin": "B0036IYN9W", "title": "Star Trek 5: the Final Frontier"}
    f = Fill(
        book=books[0],
        file=books[0].files[0],
        titles=["final frontier"],
        authors=[],
        seconds=89 * 60,
        chapters=True,
        cover=True,
        edition=st5,
    )
    assert edition_elsewhere(f, titles) == dillard
    # The book the edition is named for keeps it.
    f = Fill(
        book=books[1],
        file=books[1].files[0],
        titles=["star trek v the final frontier"],
        authors=[],
        seconds=90 * 60,
        chapters=True,
        cover=True,
        edition=st5,
    )
    assert edition_elsewhere(f, titles) is None
    # So does a book that only shares part of the title when nothing else claims it.
    f = Fill(
        book=books[0],
        file=books[0].files[0],
        titles=["final frontier"],
        authors=[],
        seconds=89 * 60,
        chapters=True,
        cover=True,
        edition={"asin": "B1", "title": "Star Trek: Final Frontier"},
    )
    assert edition_elsewhere(f, titles) is None


def test_fill_skips_an_edition_in_another_language(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch
):
    portuguese = {
        "asin": "B0DK5KGXTH",
        "title": "Surgido das Sombras [Alien: Out of the Shadows]",
        "runtime_length_min": 270,
        "authors": [{"name": "Tim Lebbon"}],
        "language": "portuguese",
    }
    english = dict(portuguese, asin="B2", title="Alien: Out of the Shadows", language="english")
    for found, want in (([portuguese], None), ([portuguese, english], english)):
        patch_all("cached_search", lambda region, title, author, found=found: found)
        f = Fill(
            book=NO_BOOK,
            file=None,
            titles=["alien out of the shadows", "out of the shadows"],
            authors=["Tim Lebbon"],
            seconds=268 * 60,
            chapters=True,
            cover=False,
        )
        find_edition(f, "us")
        assert f.edition is want


def test_lookup_cache_refetches_results_without_a_language(
    patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch
):
    calls: list[tuple[Any, ...]] = []
    patch_all(
        "_lookup_cache",
        {"us|dune|": {"t": time.time(), "products": [{"asin": "B1", "title": "Dune"}]}},
    )
    patch_all(
        "audible_get",
        lambda *a: (
            calls.append(a)
            or {
                "products": [
                    {"asin": "B1", "title": "Dune", "language": "english"},
                    {"asin": "B2", "title": "Dune"},
                ]
            }
        ),
    )
    assert [p["language"] for p in cached_search("us", "Dune", "")] == ["english", None]
    assert len(calls) == 1
    cached_search("us", "Dune", "")  # now cached, a missing language included
    assert len(calls) == 1


def test_fill_titles_skip_kinds_of_book_and_names(tmp_path: Path):
    """'Novelization' alone matched 'Alien: The Official Movie Novelization'
    by the same author; a trailing author's name is no title either."""
    root = tmp_path / "Lib"
    books: list[LibBook] = []
    for d, title, artist in (
        (
            "Star Trek/Movies/12 - Star Trek Into Darkness - Novelization",
            "Star Trek Into Darkness - Novelization",
            "Alan Dean Foster",
        ),
        (
            "Star Trek/Non-fiction/Get A Life - William Shatner",
            "Get A Life - William Shatner",
            "William Shatner",
        ),
    ):
        f = root / d / f"{title}.m4b"
        books.append(
            LibBook(
                folder=f.parent,
                files=[f],
                depth=3,
                groups=[Group(title, None, [f])],
                info={
                    f: {
                        "codec": "aac",
                        "duration": 9000,
                        "chapters": 1,
                        "album": title,
                        "title": title,
                        "artist": artist,
                        "cover": [100],
                    }
                },
            )
        )
    fills = fill_targets(books, root, "both")
    assert "star trek into darkness" in fills[0].titles
    assert "novelization" not in fills[0].titles
    assert "get a life" in fills[1].titles and "william shatner" not in fills[1].titles
    for kind in (
        "novelization",
        "abridged novelization",
        "the official movie novelization",
        "unabridged",
        "read along",
        "audio drama",
    ):
        assert GENERIC_TITLE_RE.match(kind)
    for title in ("dune", "the collector", "novel ideas", "dramatic license"):
        assert not GENERIC_TITLE_RE.match(title)


@pytest.mark.parametrize(
    "title, clean",
    [
        ("Startrek Coda - (Book 01) - Moments Asunder", "Moments Asunder"),
        ("Mistborn - Book 2 - The Well of Ascension", "The Well of Ascension"),
        ("The Expanse - Vol. 3 - Abaddon's Gate", "Abaddon's Gate"),
    ],
)
def test_title_junk_drops_a_series_and_its_number(title: str, clean: str):
    assert title_junk(title, "", "x") == clean


def test_title_junk_keeps_a_book_number_that_ends_the_title():
    assert title_junk("Dune - Book 1", "", "Dune") is None
    assert title_junk("Part 1", "", "Part 1") is None


def test_run_survives_output_that_is_not_utf8():
    import sys

    from audiobook_to_m4b.util import run

    r = run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'caf\\xe9 ok')"])
    assert r.returncode == 0 and r.stdout == "caf\ufffd ok"


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('notify_on = "fail"', "notify_on = 'fail': choose from change, failure, always"),
        ("jobs = 2.5", "jobs = 2.5: not an integer"),
        ('min_free = "lots"', "min_free = 'lots': not a number"),
        ('dry_run = "yes"', "dry_run = 'yes': use true or false"),
        ("channels = 3", "channels = 3: choose from 1, 2"),
    ],
)
def test_config_values_are_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], line: str, message: str
):
    from audiobook_to_m4b.options import parse_args

    cfg = tmp_path / "c.toml"
    cfg.write_text(line + "\n")
    with pytest.raises(SystemExit):
        parse_args(["x", "--config", str(cfg)])
    assert message in capsys.readouterr().err


def test_config_values_are_converted(tmp_path: Path):
    from audiobook_to_m4b.options import parse_args

    cfg = tmp_path / "c.toml"
    cfg.write_text(
        'fix = true\njobs = "3"\nmin_free = 5\nyear = 1999\nnotify_on = "failure"\n'
        'collection_folders = ["Star Wars"]\n'
    )
    args = parse_args(["x", "--config", str(cfg)])
    assert args.fix == "playback" and args.jobs == 3 and args.min_free == 5.0
    assert args.year == "1999" and args.notify_on == "failure"
    assert args.collection_folders == ["Star Wars"]
    # The command line still wins.
    assert parse_args(["x", "--config", str(cfg), "--jobs", "1"]).jobs == 1


@pytest.mark.parametrize(
    ("key", "value"), [("abs_token", "t0ken"), ("activation-bytes", "1a2b3c4d")]
)
def test_a_config_holding_a_secret_warns_while_others_can_read_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], key: str, value: str
):
    from audiobook_to_m4b.options import parse_args

    cfg = tmp_path / "my config.toml"
    cfg.write_text(f'{key} = "{value}"\n')
    cfg.chmod(0o644)
    parse_args(["x", "--config", str(cfg)])
    err = capsys.readouterr().err
    assert f"holds {key}, and other users can read it" in err
    assert f"`chmod 600 '{cfg}'`" in err  # quoted, for the space
    cfg.chmod(0o600)
    parse_args(["x", "--config", str(cfg)])
    assert capsys.readouterr().err == ""


def test_a_config_without_secrets_may_be_readable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from audiobook_to_m4b.options import parse_args

    cfg = tmp_path / "c.toml"
    cfg.write_text('region = "uk"\n')
    cfg.chmod(0o644)
    parse_args(["x", "--config", str(cfg)])
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("first_line", "version"),
    [
        ("ffmpeg version 9.1 Copyright (c) 2000-2026 the FFmpeg developers", (9, 1)),
        ("ffmpeg version n8.0.1 Copyright (c) 2000-2025", (8, 0)),
        ("ffmpeg version 7.1.1-1+b1 Copyright (c) 2000-2025", (7, 1)),
        ("ffmpeg version N-118896-g9f0970ee35 Copyright (c) 2000-2026", None),
    ],
)
def test_ffmpeg_version(
    monkeypatch: pytest.MonkeyPatch, first_line: str, version: tuple[int, int] | None
):
    import subprocess

    from audiobook_to_m4b import media

    done = subprocess.CompletedProcess([], 0, first_line + "\nbuilt with clang\n", "")
    monkeypatch.setattr(media, "run", lambda cmd: done)
    media.ffmpeg_release.cache_clear()
    try:
        assert media.ffmpeg_version() == version
    finally:
        media.ffmpeg_release.cache_clear()


def test_old_ffmpeg_warns_only_for_audio_copy(monkeypatch: pytest.MonkeyPatch):

    from audiobook_to_m4b import cli

    monkeypatch.setattr(cli, "ffmpeg_version", lambda: (8, 0))
    warning = cli.ffmpeg_warning(make_options(audio="copy"))
    assert warning and warning.startswith("FFmpeg 8.0 can't keep MP3s as they are")
    monkeypatch.setattr(cli, "ffmpeg_version", lambda: pytest.fail("ran ffmpeg -version"))
    assert cli.ffmpeg_warning(make_options(audio="auto")) is None
    monkeypatch.setattr(cli, "ffmpeg_version", lambda: (9, 1))
    assert cli.ffmpeg_warning(make_options(audio="copy")) is None
    monkeypatch.setattr(cli, "ffmpeg_version", lambda: None)  # a development build
    assert cli.ffmpeg_warning(make_options(audio="copy")) is None
