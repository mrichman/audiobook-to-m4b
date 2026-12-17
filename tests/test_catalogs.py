"""LibriVox and Open Library, for books Audible doesn't sell (their answers canned)."""

import io
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeMedia, PatchAll

from audiobook_to_m4b.catalogs import find_recording, librivox_get, parse_recording
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import BookPlan, plan_book, print_plan

SECTIONS = [("Out to Sea", 500), ("The Savage Home", 600), ("Life and Death", 700)]


def tarzan(seconds: float = 1800) -> dict[str, Any]:
    """LibriVox's answer for a recording of Tarzan of the Apes (as its API gives it)."""
    return {
        "id": "1303",
        "title": "Tarzan of the Apes",
        "description": "<p>Burroughs’ story of an English lord, <i>raised by apes</i>.</p>",
        "url_text_source": "https://www.gutenberg.org/ebooks/78",
        "totaltimesecs": seconds,
        "authors": [{"id": "698", "first_name": "Edgar Rice", "last_name": "Burroughs"}],
        "genres": [{"id": "3", "name": "Action & Adventure Fiction"}],
        "sections": [
            {
                "section_number": str(n),
                "title": title,
                "playtime": str(secs),
                "readers": [{"reader_id": "204", "display_name": "Mark F. Smith"}],
            }
            for n, (title, secs) in reversed(list(enumerate(SECTIONS, 1)))
        ],
    }


OPEN_LIBRARY = {
    "docs": [
        {"key": "/works/OL1", "title": "Tarzan of the Apes Tale #1", "author_name": ["Other"]},
        {
            "key": "/works/OL1418251W",
            "title": "Tarzan of the Apes",
            "author_name": ["Edgar Rice Burroughs"],
            "first_publish_year": 1912,
            "cover_i": 6608849,
        },
    ]
}


@pytest.fixture
def catalogs(patch_all: PatchAll) -> list[str]:
    """Audible finds nothing; LibriVox and Open Library answer. Returns the URLs asked."""
    asked: list[str] = []
    recording = tarzan()

    def http_json(url: str, **_: Any) -> dict[str, Any]:
        asked.append(url)
        if url.startswith("https://librivox.org/"):
            return {"books": [recording]}
        if url.startswith("https://openlibrary.org/"):
            return OPEN_LIBRARY
        pytest.fail(f"unexpected request: {url}")

    patch_all("http_json", http_json)
    patch_all("audible_get", lambda *a: {"products": []})
    return asked


@pytest.fixture
def book(fake_media: FakeMedia, tmp_path: Path) -> Path:
    d = tmp_path / "Tarzan"
    for n, (_, secs) in enumerate(SECTIONS, 1):
        tags = {"album": "Tarzan of the Apes", "artist": "Burroughs", "title": f"Part {n}"}
        fake_media(d / f"{n:02}.mp3", duration=secs, tags=tags)
    return d


def plan(tmp_path: Path, folder: Path, *extra: str) -> BookPlan:
    args = parse_args([str(tmp_path), "--config", str(tmp_path / "none.toml"), "-n", *extra])
    return plan_book(folder, args)


def test_a_recording_is_read_from_librivox():
    r = parse_recording(tarzan())
    assert r.authors == ["Edgar Rice Burroughs"] and r.readers == ["Mark F. Smith"]
    assert [t for t, _ in r.sections] == [t for t, _ in SECTIONS]  # in section order
    assert r.gutenberg == "78" and r.genre == "Action & Adventure Fiction"
    assert r.description == "Burroughs’ story of an English lord, raised by apes."


def test_lookup_turns_to_librivox_and_open_library(
    catalogs: list[str], book: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    p = plan(tmp_path, book, "--lookup", "--no-listen")
    assert p.meta["artist"] == "Edgar Rice Burroughs"  # "Burroughs" in full
    assert p.extra["narrator"] == "Mark F. Smith" and p.extra["publisher"] == "LibriVox"
    assert p.meta["date"] == "1912" and p.meta["genre"] == "Action & Adventure Fiction"
    assert p.cover_url == "https://covers.openlibrary.org/b/id/6608849-L.jpg"
    assert any("title=%5ETarzan+of+the+Apes" in u for u in catalogs)
    print_plan(p)
    out = capsys.readouterr().out
    assert "not on Audible; found LibriVox #1303 and Open Library OL1418251W" in out


def test_another_recording_gives_no_readers(
    catalogs: list[str], book: Path, tmp_path: Path, patch_all: PatchAll
):
    """A recording of another length is of the same book, not these files."""
    long = tarzan(seconds=9000)
    patch_all(
        "http_json",
        lambda url, **_: {"books": [long]} if "librivox" in url else OPEN_LIBRARY,
    )
    p = plan(tmp_path, book, "--lookup", "--no-listen")
    assert "narrator" not in p.extra and "publisher" not in p.extra
    assert p.meta["artist"] == "Edgar Rice Burroughs"
    assert any("another recording" in n for n in p.notes)


def test_a_local_cover_wins_over_open_library(catalogs: list[str], book: Path, tmp_path: Path):
    (book / "cover.jpg").write_bytes(b"\xff\xd8\xff")
    p = plan(tmp_path, book, "--lookup", "--no-listen")
    assert p.cover_url is None and p.cover == book / "cover.jpg"


def test_chapter_titles_from_librivox_sections(catalogs: list[str], book: Path, tmp_path: Path):
    p = plan(tmp_path, book, "--chapter-titles", "librivox")
    assert [t for _, _, t in p.chapters] == [t for t, _ in SECTIONS]
    assert any(n.startswith("chapter titles from LibriVox #1303 (chapter lengths") for n in p.notes)
    by_id = plan(tmp_path, book, "--chapter-titles", "librivox:1303")
    assert [t for _, _, t in by_id.chapters] == [t for t, _ in SECTIONS]
    assert any("id=1303" in u for u in catalogs)


def test_librivox_titles_need_the_same_count(
    catalogs: list[str], fake_media: FakeMedia, tmp_path: Path
):
    d = tmp_path / "Short"
    fake_media(d / "01.mp3", duration=1800, tags={"album": "Tarzan of the Apes"})
    p = plan(tmp_path, d, "--chapter-titles", "librivox")
    assert "chapter titles not used: LibriVox #1303 has 3, the audio has 1 chapters" in p.notes


def test_gutenberg_uses_the_text_librivox_read(
    catalogs: list[str], book: Path, tmp_path: Path, patch_all: PatchAll
):
    specs: list[str] = []

    def gutenberg_titles(spec: str, meta: dict[str, str]):
        specs.append(spec)
        return [t for t, _ in SECTIONS], [100, 120, 140], "Project Gutenberg #78"

    patch_all("gutenberg_titles", gutenberg_titles)
    plan(tmp_path, book, "--lookup", "--no-listen", "--chapter-titles", "gutenberg")
    assert specs == ["gutenberg:78"]


def test_librivox_says_404_when_nothing_matches(patch_all: PatchAll):
    def http_json(url: str, **_: Any) -> dict[str, Any]:
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b"{}"))

    patch_all("http_json", http_json)
    assert librivox_get(title="^Nothing") == []
    assert find_recording("Nothing", "", 60) == (None, False)
