"""--fix tags: notes such as '(Unabridged)' taken out of title tags in place
(library/retitle.py), and out of Audiobookshelf's titles."""

import json
import subprocess
from pathlib import Path

import pytest
from conftest import FakeMedia, MakeTone, RunMain, StartAbs, mp4_tags

from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.library.retitle import retitled_file


def test_the_audit_flags_notes_in_titles(fake_media: FakeMedia, tmp_path: Path):
    root = tmp_path / "Audiobooks"
    fake_media(
        root / "James Clear" / "Atomic Habits" / "Atomic Habits.m4b",
        codec="aac",
        tags={"album": "Atomic Habits (Unabridged)", "title": "Atomic Habits (Unabridged)"},
    )
    fake_media(
        root / "Diane Carey" / "Captain's Glory" / "Captain's Glory.m4b",
        codec="aac",
        tags={"album": "Captain's Glory - Abridged", "title": "Captain's Glory - Abridged"},
    )
    fake_media(
        root / "Ann Lee" / "Sky" / "01.mp3", tags={"album": "Sky (Unabridged)", "title": "One"}
    )
    books = {b.folder.name: b for b in audit_library(root)}
    [(_, note)] = [p for p in books["Atomic Habits"].problems if p[0] == "title-notes"]
    assert note == "tag 'Atomic Habits (Unabridged)', clean 'Atomic Habits'"
    assert books["Atomic Habits"].fixable("tags")
    assert not books["Atomic Habits"].fixable("all")  # it plays: no rebuild for a title
    assert not books["Captain's Glory"].has("title-notes")  # "Abridged" says what it is
    assert not books["Sky"].has("title-notes")  # only MP4 files are retagged


def tagged_m4b(make_tone: MakeTone, out: Path, **tags: str) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = make_tone(out.with_suffix(".raw.m4a"), "1", 4, codec="aac")
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(raw), "-c", "copy", *meta, str(out)], check=True
    )
    raw.unlink()
    return out


def audio_md5(path: Path) -> str:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-c", "copy", "-f", "md5", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


@pytest.fixture
def book(make_tone: MakeTone, tmp_path: Path) -> Path:
    f = tagged_m4b(
        make_tone,
        tmp_path / "Audiobooks" / "Iain M. Banks" / "Excession" / "Excession.m4b",
        title="Excession (128kbps)",
        album="Excession (128kbps)",
        artist="Iain M. Banks",
    )
    from mutagen.mp4 import MP4

    mp4 = MP4(str(f))
    assert mp4.tags is not None
    mp4.tags["soal"] = ["Excession (128kbps)"]
    mp4.save()  # pyright: ignore[reportUnknownMemberType]
    return f


@pytest.mark.ffmpeg
def test_fix_tags_cleans_the_titles_in_place(book: Path, tmp_path: Path, run_main: RunMain):
    before = audio_md5(book)
    assert run_main(str(tmp_path / "Audiobooks"), "--audit", "--fix", "tags") == 0
    tags = mp4_tags(book)
    assert (tags["\xa9nam"], tags["\xa9alb"], tags["soal"]) == (["Excession"],) * 3
    assert tags["\xa9ART"] == ["Iain M. Banks"]  # the rest as it was
    assert audio_md5(book) == before
    record = json.loads(retitled_file().read_text())
    assert record[str(book)]["tags"] == {
        "\xa9nam": "Excession (128kbps)",
        "\xa9alb": "Excession (128kbps)",
        "soal": "Excession (128kbps)",
    }


@pytest.mark.ffmpeg
def test_retitling_again_keeps_the_first_old_titles(book: Path, tmp_path: Path, run_main: RunMain):
    root = str(tmp_path / "Audiobooks")
    assert run_main(root, "--audit", "--fix", "tags") == 0
    assert run_main(root, "--audit", "--fix", "tags") == 0  # nothing left to do
    assert json.loads(retitled_file().read_text())[str(book)]["tags"]["\xa9nam"] == (
        "Excession (128kbps)"
    )


@pytest.mark.ffmpeg
def test_a_dry_run_retags_nothing(
    book: Path, tmp_path: Path, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    before = book.read_bytes()
    assert run_main(str(tmp_path / "Audiobooks"), "--audit", "--fix", "tags", "-n") == 0
    assert "title: 'Excession (128kbps)' -> 'Excession'" in capsys.readouterr().err
    assert book.read_bytes() == before
    assert not retitled_file().exists()


@pytest.mark.ffmpeg
def test_audiobookshelf_gets_its_own_title_cleaned(
    book: Path, tmp_path: Path, run_main: RunMain, fake_abs: StartAbs
):
    fake = fake_abs()
    fake.scan()
    [item] = fake.items.values()
    item["media"]["metadata"]["title"] = "Excession: A Culture Novel (128kbps)"  # edited there
    argv = ["--audit", "--fix", "tags", "--abs-scan", "--abs-url", fake.url]
    assert run_main(str(tmp_path / "Audiobooks"), *argv, "--abs-token", fake.TOKEN) == 0
    assert item["media"]["metadata"]["title"] == "Excession: A Culture Novel"
