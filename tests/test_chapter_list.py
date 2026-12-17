"""--chapters-out and --chapters-in: an .m4b's chapters as text, edited and put back."""

import re
from pathlib import Path

import pytest
from conftest import FakeMedia, FFprobe, MakeTone, PatchAll, RunMain, StartAbs, make_options

from audiobook_to_m4b.chapter_list import (
    format_chapters,
    parse_chapters,
    run_chapter_edit,
    target_file,
)
from audiobook_to_m4b.output import ExitCode
from audiobook_to_m4b.util import BookError


def test_format_then_parse_gives_the_same_chapters():
    chapters = [(0.0, 41.25, "Opening Credits"), (41.25, 3723.0, "Chapter 1: The White Ape")]
    text = format_chapters(chapters, "Tarzan.m4b")
    assert text.splitlines()[3:] == [
        "0:00:00 Opening Credits",
        "0:00:41.250 Chapter 1: The White Ape",
    ]
    assert parse_chapters(text, 7200.0) == [
        (0.0, 41.25, "Opening Credits"),
        (41.25, 7200.0, "Chapter 1: The White Ape"),
    ]


def test_parse_takes_short_times_and_skips_comments():
    text = "# mine\n\n0:00 Start\n  2:05.5   Middle  \n1:00:00 End\n"
    assert parse_chapters(text, 4000) == [
        (0.0, 125.5, "Start"),
        (125.5, 3600.0, "Middle"),
        (3600.0, 4000, "End"),
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "no chapters listed"),
        ("0:00:05 Late\n", "line 1: the first chapter must start at 0:00:00"),
        ("0:00:00 A\n0:01:00 B\n0:00:30 C\n", "line 3: 0:00:30 isn't after the chapter before"),
        ("0:00:00 A\n0:01:00\n", "line 2: expected a time and a title"),
        ("0:00:00 A\n0:61:00 B\n", "line 2: not a time"),
        ("0:00:00 A\n2:00:00 B\n", "line 2: 2:00:00 is past the end of the audio (1:00:00)"),
    ],
)
def test_parse_names_the_line_at_fault(text: str, message: str):
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_chapters(text, 3600)


def test_target_is_the_file_or_the_one_in_a_folder(tmp_path: Path):
    book = tmp_path / "Book" / "Book.m4b"
    book.parent.mkdir()
    book.touch()
    assert target_file(book) == book
    assert target_file(book.parent) == book
    (book.parent / "Other.m4b").touch()
    with pytest.raises(BookError, match=r"holds 2 \.m4b files"):
        target_file(book.parent)
    mp3 = book.with_suffix(".mp3")
    mp3.touch()
    with pytest.raises(BookError, match=r"isn't an \.m4b"):
        target_file(mp3)


def test_chapters_out_writes_the_list(
    fake_media: FakeMedia, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    book = fake_media(
        tmp_path / "Book" / "Book.m4b",
        codec="aac",
        duration=600,
        chapters=[(0, 300, "Opening"), (300, 600, "The Middle")],
    )
    out = tmp_path / "chapters.txt"
    status, written = run_chapter_edit(book.parent, make_options(chapters_out=str(out)))
    assert (status, written) == (ExitCode.OK, [])
    assert out.read_text().splitlines()[3:] == ["0:00:00 Opening", "0:05:00 The Middle"]
    run_chapter_edit(book, make_options(chapters_out="-"))
    assert capsys.readouterr().out.endswith("0:05:00 The Middle\n")


def test_chapters_in_dry_run_shows_the_changes(
    fake_media: FakeMedia,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    patch_all: PatchAll,
):
    book = fake_media(
        tmp_path / "Book.m4b",
        codec="aac",
        duration=600,
        chapters=[(0, 300, "Opening"), (300, 600, "The White Aip")],
    )
    patch_all("rewrite_mp4", lambda *_: pytest.fail("a dry run rewrote the file"))
    edited = tmp_path / "edited.txt"
    edited.write_text("0:00:00 Opening\n0:05:00 The White Ape\n")
    status, written = run_chapter_edit(book, make_options(chapters_in=str(edited), dry_run=True))
    assert (status, written) == (ExitCode.OK, [])
    out = capsys.readouterr().out
    assert "-0:05:00 The White Aip" in out and "+0:05:00 The White Ape" in out
    # The same list again: nothing to do.
    edited.write_text("0:00:00 Opening\n0:05:00 The White Aip\n")
    run_chapter_edit(book, make_options(chapters_in=str(edited)))
    assert "already as listed" in capsys.readouterr().out


def test_chapters_in_reports_a_bad_list(
    fake_media: FakeMedia, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    book = fake_media(tmp_path / "Book.m4b", codec="aac", duration=60, chapters=[(0, 60, "A")])
    bad = tmp_path / "bad.txt"
    bad.write_text("0:00:00 A\n5:00 B\n")
    status, _ = run_chapter_edit(book, make_options(chapters_in=str(bad)))
    assert status == ExitCode.FAILED
    assert "bad.txt: line 2: 0:05:00 is past the end of the audio" in capsys.readouterr().err


def test_in_and_out_go_alone():
    with pytest.raises(SystemExit):
        make_options("--chapters-in", "a", "--chapters-out", "b")
    with pytest.raises(SystemExit):
        make_options("--chapters-in", "a", "--batch")


@pytest.mark.ffmpeg
def test_edit_an_m4b_and_tell_audiobookshelf(
    run_main: RunMain,
    tmp_path: Path,
    make_tone: MakeTone,
    ffprobe: FFprobe,
    fake_abs: StartAbs,
    capsys: pytest.CaptureFixture[str],
):
    """Build a book, write its chapters out, fix a title and move a start,
    put them back: the audio is untouched and Audiobookshelf follows."""
    src = tmp_path / "Ann Lee - Sky"
    src.mkdir()
    for n, name in enumerate(("Dawn", "Noon", "Dusk"), 1):
        make_tone(src / f"{n:02} {name}.mp3", "1", 4)
    book = tmp_path / "Audiobooks" / "Ann Lee" / "Sky" / "Sky.m4b"
    assert run_main(str(src), "-o", str(book), "--audio", "aac", "--cover-source", "local") == 0
    before = ffprobe(book)
    fake = fake_abs()
    fake.scan()

    listing = tmp_path / "chapters.txt"
    assert run_main(str(book.parent), "--chapters-out", str(listing)) == 0
    lines = listing.read_text().splitlines()
    assert [ln.split(" ", 1)[1] for ln in lines[3:]] == ["01 Dawn", "02 Noon", "03 Dusk"]
    lines[4] = "0:00:05.500 The Second Part"
    listing.write_text("\n".join(lines) + "\n")

    assert run_main(str(book), "--chapters-in", str(listing), *fake.args()) == 0
    after = ffprobe(book)
    got = [(round(float(c["start_time"]), 3), c["tags"]["title"]) for c in after["chapters"]]
    assert [t for _, t in got] == ["01 Dawn", "The Second Part", "03 Dusk"]
    assert got[:2] == [(0.0, "01 Dawn"), (5.5, "The Second Part")]
    assert after["format"]["duration"] == before["format"]["duration"]
    stored = fake.item_at("Ann Lee/Sky")["media"]["chapters"]
    assert [c["title"] for c in stored] == [c["tags"]["title"] for c in after["chapters"]]
    assert "chapters updated to match the file" in capsys.readouterr().err
