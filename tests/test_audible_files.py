"""Audible's .aa and .aax files (audible_files.py): the key before each .aax
input, kept out of --debug, in concat lists; asked for before a build; and
how the audit reports them. No real Audible file: their probes are described."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeMedia, RunMain

from audiobook_to_m4b import audible_files, output
from audiobook_to_m4b.audible_files import concat_option, masked, with_key
from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import plan_book
from audiobook_to_m4b.report import write_concat
from audiobook_to_m4b.util import BookError, run

KEY = "1a2b3c4d"


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(audible_files, "activation_bytes", KEY)
    return KEY


def test_the_key_goes_before_each_aax_input_only(key: str):
    cmd = ["ffmpeg", "-ss", "5", "-i", "/b/Book.AAX", "-i", "/b/cover.jpg", "out.m4b"]
    assert with_key(cmd) == [
        *("ffmpeg", "-ss", "5", "-activation_bytes", key, "-i", "/b/Book.AAX"),
        *("-i", "/b/cover.jpg", "out.m4b"),
    ]
    probe = ["ffprobe", "-v", "error", "-show_format", "/b/Book.aax"]
    assert with_key(probe) == [*probe[:-1], "-activation_bytes", key, "/b/Book.aax"]
    assert with_key(["ffprobe", "-i", "/b/a.aax", "-of", "json"])[1:3] == ["-activation_bytes", key]


def test_no_key_without_an_aax_input_or_a_key(key: str, monkeypatch: pytest.MonkeyPatch):
    assert with_key(["ffmpeg", "-i", "a.mp3", "b.m4b"]) == ["ffmpeg", "-i", "a.mp3", "b.m4b"]
    assert with_key(["ffmpeg", "-i", "a.aa", "b.m4b"]) == ["ffmpeg", "-i", "a.aa", "b.m4b"]
    assert with_key(["mlx_whisper", "x.aax"]) == ["mlx_whisper", "x.aax"]  # not FFmpeg's
    monkeypatch.setattr(audible_files, "activation_bytes", None)
    assert with_key(["ffmpeg", "-i", "a.aax", "b.m4b"]) == ["ffmpeg", "-i", "a.aax", "b.m4b"]


def test_every_command_gets_the_key_but_debug_hides_it(
    key: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    ran: list[list[str]] = []

    def fake_run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(output, "debug", True)
    run(["ffprobe", "-show_format", "/b/Book.aax"])
    assert ran == [["ffprobe", "-show_format", "-activation_bytes", key, "/b/Book.aax"]]
    err = capsys.readouterr().err
    assert key not in err and "-activation_bytes XXXXXXXX /b/Book.aax" in err
    assert masked(["ffmpeg", "-activation_bytes", key]) == [
        "ffmpeg",
        "-activation_bytes",
        "XXXXXXXX",
    ]


def test_a_concat_list_names_the_key_after_each_aax(
    key: str, fake_media: FakeMedia, tmp_path: Path
):
    from audiobook_to_m4b.discovery import load_track

    tracks = [
        load_track(fake_media(tmp_path / "Part 1.aax", codec="aac")),
        load_track(fake_media(tmp_path / "Part 2.mp3")),
    ]
    text = write_concat(tracks, [60.0, 60.0], tmp_path / "list.txt").read_text()
    assert text.splitlines() == [
        "ffconcat version 1.0",
        f"file '{tmp_path / 'Part 1.aax'}'",
        f"option activation_bytes {key}",
        "duration 60.000000",
        f"file '{tmp_path / 'Part 2.mp3'}'",
        "duration 60.000000",
    ]
    assert concat_option(tmp_path / "x.aa") == ""


@pytest.mark.parametrize("bad", ["1a2b3c", "1a2b3c4d5e", "zzzzzzzz"])
def test_activation_bytes_must_be_8_hex_digits(
    run_main: RunMain, capsys: pytest.CaptureFixture[str], tmp_path: Path, bad: str
):
    with pytest.raises(SystemExit) as e:
        run_main(str(tmp_path), "--activation-bytes", bad)
    assert e.value.code == 2
    assert "8 hex digits" in capsys.readouterr().err


def test_activation_bytes_from_the_config(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('activation_bytes = "1A2B3C4D"\n')
    assert parse_args([str(tmp_path), "--config", str(cfg)]).activation_bytes == "1a2b3c4d"


def book_args(tmp_path: Path) -> Any:
    return parse_args([str(tmp_path), "--config", str(tmp_path / "none.toml"), "-n"])


def test_an_aax_book_without_the_key_stops_before_anything_runs(
    fake_media: FakeMedia, tmp_path: Path
):
    book = tmp_path / "Larry Niven - Ringworld"
    fake_media(book / "Ringworld.aax", codec="aac")
    with pytest.raises(
        BookError, match=r"Ringworld\.aax is an Audible \.aax file.*activation_bytes"
    ):
        plan_book(book, book_args(tmp_path))


def test_an_aax_book_with_the_key_keeps_its_aac(key: str, fake_media: FakeMedia, tmp_path: Path):
    book = tmp_path / "Larry Niven - Ringworld"
    fake_media(
        book / "Ringworld.aax",
        codec="aac",
        duration=3600,
        chapters=[(0, 1800, "Chapter 1"), (1800, 3600, "Chapter 2")],
    )
    plan = plan_book(book, book_args(tmp_path))
    assert plan.audio.mode == "copy"
    assert [c[2] for c in plan.chapters] == ["Chapter 1", "Chapter 2"]


def test_an_aa_book_needs_no_key(fake_media: FakeMedia, tmp_path: Path):
    book = tmp_path / "Larry Niven - Ringworld"
    fake_media(book / "Ringworld_MP332.aa", codec="mp3", channels=1, bit_rate=32000)
    plan = plan_book(book, book_args(tmp_path))
    assert plan.audio.mode == "alac"  # MP3 is encoded, as from any other MP3


def test_the_audit_reports_audible_files_and_fixes_what_it_can_open(
    fake_media: FakeMedia, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root = tmp_path / "library"
    fake_media(root / "Larry Niven" / "Ringworld" / "Ringworld_MP332.aa", codec="mp3")
    fake_media(root / "Larry Niven" / "Protector" / "Protector.aax", codec="aac")

    def problems(books: list[Any], title: str) -> dict[str, str]:
        b = next(b for b in books if b.folder.name == title)
        return dict(b.problems)

    books = audit_library(root)
    assert problems(books, "Ringworld")["audible"] == "Ringworld_MP332.aa"
    assert "separate" not in problems(books, "Ringworld")
    assert problems(books, "Protector")["audible"] == (
        "Protector.aax; set activation_bytes to convert it"
    )
    fixable = {b.folder.name: b.fixable("playback") for b in books}
    assert fixable == {"Ringworld": True, "Protector": False}

    monkeypatch.setattr(audible_files, "activation_bytes", KEY)
    books = audit_library(root)
    assert problems(books, "Protector")["audible"] == "Protector.aax"
    assert all(b.fixable("playback") for b in books)


@pytest.mark.ffmpeg
def test_real_ffmpeg_takes_the_key_at_every_step(
    run_main: RunMain, make_tone: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """An unencrypted AAC file named .aax: the same demuxer reads it and takes
    -activation_bytes without needing it, so the whole build (probes, the
    concat list's option line, the copy, the checks) runs with the key in
    place, as it would for a real one."""
    book = tmp_path / "Larry Niven - Ringworld"
    book.mkdir()
    for n in (1, 2):
        make_tone(book / f"Part {n}.aax", "1", 6, codec="aac", extra=["-f", "mp4", "-y"])
    assert run_main(str(book), "--debug", "--activation-bytes", KEY.upper()) == 0
    out = book / "Ringworld.m4b"
    assert out.stat().st_size > 0
    err = capsys.readouterr().err
    assert "-activation_bytes XXXXXXXX '" in err  # before each probed .aax
    assert "-f concat" in err  # the build and its check read them through the list
    assert KEY not in err.lower()
