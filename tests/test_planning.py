"""Planning a book from what ffprobe says about its files, without FFmpeg.

fake_media describes each file instead of making it, so these run in
milliseconds and need no FFmpeg; the tests marked ffmpeg build real ones.
"""

from pathlib import Path

import pytest
from conftest import FakeMedia

from audiobook_to_m4b.discovery import load_track
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import plan_book
from audiobook_to_m4b.probe import audit_probe
from audiobook_to_m4b.util import BookError


def plan(tmp_path: Path, folder: Path, *extra: str):
    args = parse_args([str(tmp_path), "--config", str(tmp_path / "none.toml"), "-n", *extra])
    return plan_book(folder, args)


def test_a_track_is_read_from_ffprobe(fake_media: FakeMedia, tmp_path: Path):
    t = load_track(
        fake_media(
            tmp_path / "01.m4a",
            codec="aac",
            duration=125.5,
            rate=22050,
            channels=1,
            tags={"TITLE": "Opening", "Album": "Spoken"},
            chapters=[(0, 60, "One"), (60, 125.5, "Two")],
            cover=500,
        )
    )
    assert (t.codec, t.duration, t.sample_rate, t.channels) == ("aac", 125.5, 22050, 1)
    assert t.tags == {"title": "Opening", "album": "Spoken"}  # keys lower-cased
    assert t.chapters == [(0.0, 60.0, "One"), (60.0, 125.5, "Two")]
    assert t.has_art and not t.video


def test_editing_cues_are_not_chapters(fake_media: FakeMedia, tmp_path: Path):
    t = load_track(
        fake_media(tmp_path / "01.mp3", chapters=[(0, 10, "Marker 7"), (10, 60, "Marker 5")])
    )
    assert t.chapters == []


def test_a_file_ffprobe_cant_read_stops_the_plan(fake_media: FakeMedia, tmp_path: Path):
    book = tmp_path / "Ann Lee - Spoken"
    fake_media(book / "01.mp3")
    (book / "02.mp3").write_bytes(b"not audio")  # not described: ffprobe fails
    with pytest.raises(BookError, match=r"ffprobe failed on 02\.mp3"):
        plan(tmp_path, book)


def test_one_chapter_per_file(fake_media: FakeMedia, tmp_path: Path):
    book = tmp_path / "Ann Lee - Spoken"
    for i, length in enumerate((600, 450, 900), 1):
        fake_media(book / f"{i:02}.mp3", duration=length)
    p = plan(tmp_path, book)
    assert p.chapters == [
        (0, 600.0, "Chapter 1"),
        (600.0, 1050.0, "Chapter 2"),
        (1050.0, 1950.0, "Chapter 3"),
    ]
    assert p.total == 1950.0


@pytest.mark.parametrize(
    ("codec", "ext", "summary"),
    [
        ("aac", "m4a", "copy aac unchanged"),
        ("mp3", "mp3", "ALAC lossless"),  # MP3 in .m4b won't play on Apple devices
    ],
)
def test_aac_is_kept_and_mp3_becomes_alac(
    fake_media: FakeMedia, tmp_path: Path, codec: str, ext: str, summary: str
):
    book = tmp_path / "Ann Lee - Spoken"
    fake_media(book / f"01.{ext}", codec=codec)
    fake_media(book / f"02.{ext}", codec=codec)
    assert plan(tmp_path, book).audio.summary.startswith(summary)


def test_a_single_m4b_keeps_its_chapters_and_tags(fake_media: FakeMedia, tmp_path: Path):
    book = tmp_path / "Bo Ray - One File"
    fake_media(
        book / "book.m4b",
        codec="aac",
        duration=900,
        tags={"title": "One File", "artist": "Bo Ray", "narrator": "Cy Moor"},
        chapters=[(0, 300, "Opening"), (300, 900, "The Middle")],
    )
    p = plan(tmp_path, book, "--output", str(tmp_path / "out.m4b"))
    assert p.chapters == [(0.0, 300.0, "Opening"), (300.0, 900.0, "The Middle")]
    assert p.meta["artist"] == "Bo Ray" and p.meta["composer"] == "Cy Moor"
    assert p.extra["sort_artist"] == "Ray, Bo"


def test_audit_reads_cover_size_and_series(fake_media: FakeMedia, tmp_path: Path):
    f = fake_media(
        tmp_path / "book.m4b",
        codec="aac",
        tags={"title": "Kenobi", "series": "Star Wars", "series-part": "3"},
        cover=1400,
    )
    got = audit_probe(f)
    assert (got["series"], got["series_part"], got["cover"]) == ("Star Wars", "3", (1400, 1400))
    assert got["ok"] and not got["damaged"]


def test_audit_flags_a_damaged_file(fake_media: FakeMedia, tmp_path: Path):
    f = tmp_path / "cut-short.m4b"
    f.write_bytes(b"\0" * 64)  # not described: ffprobe fails, as on a cut-short download
    got = audit_probe(f)
    assert not got["ok"] and got["damaged"]
    assert got["error"] == "Invalid data found when processing input"
