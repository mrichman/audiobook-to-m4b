"""--interactive: answers come from a fake stdin (no network, no Whisper)."""

import io
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MakeCover, MakeTone, PatchAll, RunMain, mp4_tags
from test_build import FILE1, FILE2

from audiobook_to_m4b.audible import Lookup, apply_lookup, placeholder_author
from audiobook_to_m4b.interactive import drop_options, suggest_aac_bitrate
from audiobook_to_m4b.options import build_parser


@pytest.fixture
def answer(patch_all: PatchAll, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Feed these answers to the questions, one per line, as if at a terminal."""

    def go(*lines: str) -> None:
        patch_all("interactive_tty", lambda: True)
        patch_all("whisper_exe", lambda _args: None)
        monkeypatch.setattr("sys.stdin", io.StringIO("".join(f"{x}\n" for x in lines)))

    return go


@pytest.fixture
def book(tmp_path: Path, make_tone: MakeTone, make_cover: MakeCover) -> Path:
    d = tmp_path / "Jane Author - Test Book"
    d.mkdir()
    make_tone(d / "01 Part One.mp3", *FILE1)
    make_tone(d / "02 Part Two.mp3", *FILE2)
    make_cover(d / "cover.jpg")
    return d


def test_drop_options():
    ap = build_parser()
    argv = [
        "dir",
        "--lookup",
        "--audio",
        "aac",
        "-b",
        "64k",
        "--fix",
        "all",
        "--only",
        "x",
        "--chapters=silence",
        "--report",
        "--fill",
        "--abs-scan",
    ]
    assert drop_options(argv, {"lookup", "audio", "fix", "chapters", "fill"}, ap) == [
        "dir",
        "-b",
        "64k",
        "--only",
        "x",
        "--report",
        "--abs-scan",
    ]


def test_suggested_aac_bitrate_is_at_least_the_source():
    assert suggest_aac_bitrate(96, 2, False) == 96
    assert suggest_aac_bitrate(100, 2, False) == 128
    assert suggest_aac_bitrate(0, 1, True) == 64


@pytest.mark.ffmpeg
def test_needs_a_terminal(run_main: RunMain, book: Path):
    assert run_main(str(book), "--interactive") == 2
    assert not list(book.glob("*.m4b"))


@pytest.mark.ffmpeg
def test_recommended_answers_build_the_book(
    run_main: RunMain, answer: Callable[..., None], book: Path
):
    answer(
        "",  # task: one book (recommended)
        "",  # audio: lossless ALAC (recommended for MP3)
        "n",  # no Audible lookup
        "",  # chapters: one per file
        "",  # use the title and author shown
        "",  # write into the folder
        "",  # no report
        "",  # don't archive the sources
        "",
    )  # go ahead
    assert run_main(str(book), "-i") == 0
    out = book / "Test Book.m4b"
    tags = mp4_tags(out)
    assert tags["\xa9nam"] == ["Test Book"] and tags["\xa9ART"] == ["Jane Author"]
    assert out.stat().st_size > 0


@pytest.mark.ffmpeg
def test_quit_at_the_confirmation_writes_nothing(
    run_main: RunMain, answer: Callable[..., None], book: Path
):
    answer("", "", "n", "", "", "", "", "", "3")
    assert run_main(str(book), "-i") == 1
    assert not list(book.glob("*.m4b"))


@pytest.mark.ffmpeg
def test_series_title_is_suggested_when_neighbours_use_it(
    run_main: RunMain, answer: Callable[..., None], tmp_path: Path, make_tone: MakeTone
):
    shelf = tmp_path / "Saga"
    d = shelf / "Space Saga 01 - The Start"
    d.mkdir(parents=True)
    (shelf / "Space Saga 02 - The Middle").mkdir()
    make_tone(d / "01.mp3", *FILE1)
    make_tone(d / "02.mp3", *FILE2)
    answer(
        "",
        "",
        "n",
        "",
        "",  # title: "Space Saga 01 - The Start" (recommended: a neighbour matches)
        "",
        "",
        "",
        "",
        "",
    )
    assert run_main(str(d), "-i", "--author", "Ann Writer") == 0
    tags = mp4_tags(d / "Space Saga 01 - The Start.m4b")
    assert tags["\xa9nam"] == ["Space Saga 01 - The Start"]
    assert tags["\xa9mvn"] == ["Space Saga"] and tags["\xa9mvi"] == [1]


@pytest.mark.ffmpeg
def test_change_answers_then_build(run_main: RunMain, answer: Callable[..., None], book: Path):
    answer(
        "",
        "",
        "n",
        "",
        "",
        "",
        "",
        "",
        "2",  # change my answers
        "2",
        "64k",  # audio: AAC at 64k
        "n",
        "",
        "",
        "",
        "",
        "",  # the rest as before
        "",
    )  # go ahead
    assert run_main(str(book), "-i") == 0
    from conftest import probe

    info = probe(book / "Test Book.m4b")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert audio["codec_name"] == "aac"


@pytest.mark.parametrize(
    ("name", "junk"),
    [
        ("Audiobook", True),
        (" various artists ", True),
        ("Unknown Author", True),
        ("Jude Watson", False),
    ],
)
def test_placeholder_author(name: str, junk: bool):
    assert placeholder_author(name) is junk


def test_lookup_replaces_a_placeholder_author():
    meta = {"artist": "Audiobook", "album_artist": "Audiobook", "title": "T"}
    lk = Lookup(work={"authors": [{"name": "Jude Watson"}]}, edition=None, reason="test")
    assert "author" in apply_lookup(lk, meta, {}, set(), {})
    assert meta["artist"] == "Jude Watson"
