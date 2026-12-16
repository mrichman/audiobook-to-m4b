"""End-to-end builds on generated audio (needs ffmpeg; no network, no Whisper)."""

import itertools
import subprocess
from pathlib import Path
from typing import Any, override

import pytest
from conftest import FFprobe, MakeCover, MakeTone, RunMain, mp4_tags

from audiobook_to_m4b.audiobookshelf import AbsServer, abs_sync_chapters
from audiobook_to_m4b.metadata import write_extra_atoms

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg

# 0-25 s tone, 25-30 s silence, 30-55 s tone (ends mid-"speech").
FILE1 = ("between(t,0,25)+between(t,30,55)", 55)
# 0-20 s tone, 20-25 s silence, 25-40 s tone, then 3 s of trailing silence.
FILE2 = ("between(t,0,20)+between(t,25,40)", 43)


def pcm_md5(path: Path, rate: int = 22050) -> str:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            "-f",
            "hash",
            "-hash",
            "md5",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def concat_md5(files: list[Path], tmp: Path) -> str:
    """MD5 (ffmpeg's hash format) of each file decoded on its own, joined."""
    import hashlib

    pcm = b"".join(
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(f), "-map", "0:a:0", "-f", "s16le", "-"],
            check=True,
            capture_output=True,
        ).stdout
        for f in files
    )
    return "MD5=" + hashlib.md5(pcm, usedforsecurity=False).hexdigest()


@pytest.fixture
def mp3_book(tmp_path: Path, make_tone: MakeTone, make_cover: MakeCover) -> Path:
    d = tmp_path / "Jane Author - Test Book"
    d.mkdir()
    make_tone(d / "01 Part One.mp3", *FILE1)
    # No Xing/LAME header: ffprobe has to estimate this file's length.
    make_tone(d / "02 Part Two.mp3", *FILE2, extra=["-write_xing", "0"])
    make_cover(d / "cover.jpg")
    return d


def test_mp3_to_alac_is_lossless_and_apple_ready(
    mp3_book: Path, run_main: RunMain, ffprobe: FFprobe, tmp_path: Path
):
    assert (
        run_main(
            str(mp3_book), "--narrator", "Some Reader", "--series", "Tests", "--series-part", "2"
        )
        == 0
    )
    out = mp3_book / "Test Book.m4b"
    info = ffprobe(out)
    streams = info["streams"]
    assert next(s for s in streams if s["codec_type"] == "audio")["codec_name"] == "alac"
    assert any(s["codec_type"] == "data" for s in streams), "QuickTime chapter track"
    assert any(s.get("disposition", {}).get("attached_pic") for s in streams), "cover"
    assert [c["tags"]["title"] for c in info["chapters"]] == ["01 Part One", "02 Part Two"]
    assert pcm_md5(out) == concat_md5(sorted(mp3_book.glob("*.mp3")), tmp_path)
    tags = mp4_tags(out)
    assert tags["\xa9nrt"] == ["Some Reader"]
    assert tags["\xa9mvn"] == ["Tests"] and tags["\xa9mvi"] == [2]
    assert tags["soar"] == ["Author, Jane"]
    assert tags["stik"] == [2]


def test_mp3_copy_keeps_packets_and_steady_timestamps(
    mp3_book: Path, run_main: RunMain, ffprobe: FFprobe
):
    assert run_main(str(mp3_book), "--audio", "copy") == 0
    out = mp3_book / "Test Book.m4b"
    assert (
        next(s for s in ffprobe(out)["streams"] if s["codec_type"] == "audio")["codec_name"]
        == "mp3"
    )
    pts = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "packet=pts,duration",
            "-of",
            "csv=p=0",
            str(out),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    steps = {int(b.split(",")[0]) - int(a.split(",")[0]) for a, b in itertools.pairwise(pts)}
    assert len(steps) == 1, f"irregular packet timestamps: {sorted(steps)[:5]}"


def test_silence_chapters_carry_across_files(mp3_book: Path, run_main: RunMain, ffprobe: FFprobe):
    assert run_main(str(mp3_book), "--chapters", "silence") == 0
    starts = [float(c["start_time"]) for c in ffprobe(mp3_book / "Test Book.m4b")["chapters"]]
    # File 1 ends mid-tone, so its second chapter runs on into file 2; the
    # trailing silence at the end of the book starts nothing.
    assert len(starts) == 3
    assert starts[1] == pytest.approx(29.5, abs=0.3)
    assert starts[2] == pytest.approx(55 + 24.5, abs=0.5)


def test_chapter_titles_from_file(
    mp3_book: Path, run_main: RunMain, ffprobe: FFprobe, tmp_path: Path
):
    names = tmp_path / "titles.txt"
    names.write_text("Beginning\n\nMiddle\nEnd\n")
    assert run_main(str(mp3_book), "--chapters", "silence", "--chapter-titles", str(names)) == 0
    titles = [c["tags"]["title"] for c in ffprobe(mp3_book / "Test Book.m4b")["chapters"]]
    assert titles == ["Beginning", "Middle", "End"]


def test_long_chapters_with_embedded_art_keep_the_chapter_track(
    tmp_path: Path, make_tone: MakeTone, make_cover: MakeCover, run_main: RunMain, ffprobe: FFprobe
):
    # Chapters over ~152 s overflowed the chapter track when the cover came from
    # an MP3's attached picture.
    d = tmp_path / "Art Book"
    d.mkdir()
    art = make_cover(tmp_path / "art.jpg")
    for i in (1, 2):
        plain = make_tone(tmp_path / f"p{i}.mp3", "1", 200)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(plain),
                "-i",
                str(art),
                "-map",
                "0",
                "-map",
                "1",
                "-c",
                "copy",
                "-id3v2_version",
                "3",
                str(d / f"{i:02d}.mp3"),
            ],
            check=True,
        )
    for mode in ("alac", "copy"):
        assert run_main(str(d), "--audio", mode, "-f") == 0
        info = ffprobe(d / "Art Book.m4b")
        assert any(s["codec_type"] == "data" for s in info["streams"]), mode
        assert len(info["chapters"]) == 2


def test_aac_inputs_are_copied(
    tmp_path: Path, make_tone: MakeTone, run_main: RunMain, ffprobe: FFprobe
):
    d = tmp_path / "AAC Book"
    d.mkdir()
    for i in (1, 2):
        make_tone(d / f"{i}.m4a", "1", 12, codec="aac")
    assert run_main(str(d)) == 0
    audio = next(s for s in ffprobe(d / "AAC Book.m4b")["streams"] if s["codec_type"] == "audio")
    assert audio["codec_name"] == "aac"


def test_existing_m4b_converted_in_place_keeps_chapters_and_tags(
    tmp_path: Path, make_tone: MakeTone, make_cover: MakeCover, run_main: RunMain, ffprobe: FFprobe
):
    d = tmp_path / "Old"
    d.mkdir()
    # An MP3-in-MP4 .m4b with its own chapters and tags, as --audio copy makes.
    src = d / "Dune.m4b"
    raw = make_tone(tmp_path / "raw.mp3", "1", 40)
    meta = tmp_path / "meta.txt"
    meta.write_text(
        ";FFMETADATA1\ntitle=Dune\nalbum=Dune\nartist=Frank Herbert\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=15000\ntitle=Book One\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=15000\nEND=40000\ntitle=Book Two\n"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(raw),
            "-i",
            str(meta),
            "-map",
            "0",
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            "-c",
            "copy",
            "-f",
            "mp4",
            str(src),
        ],
        check=True,
    )
    write_extra_atoms(src, {"narrator": "Scott Brick", "series": "Dune", "series_part": "1"})
    assert run_main(str(d), "-f") == 0
    info = ffprobe(src)
    assert next(s for s in info["streams"] if s["codec_type"] == "audio")["codec_name"] == "alac"
    assert [c["tags"]["title"] for c in info["chapters"]] == ["Book One", "Book Two"]
    assert mp4_tags(src)["\xa9nrt"] == ["Scott Brick"]
    assert not list(d.glob(".*partial*"))


def test_normalize_needs_reencode_and_changes_level(
    mp3_book: Path, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(mp3_book), "--audio", "copy", "--normalize") == 1
    assert "re-encodes" in capsys.readouterr().err
    assert run_main(str(mp3_book), "--normalize", "-16") == 0
    out = capsys.readouterr()
    assert "normalized to -16 LUFS" in out.out
    assert "lossless" not in out.err.split("checks passed")[-1].splitlines()[0]


def test_verify_flags_mp3_in_mp4(
    mp3_book: Path, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(mp3_book), "--audio", "copy") == 0
    err = capsys.readouterr().err
    assert "won't play in Apple Books" in err
    assert "packets identical" in err


def test_archive_sources_after_verified_build(mp3_book: Path, run_main: RunMain, tmp_path: Path):
    archive = tmp_path / "archive"
    assert run_main(str(mp3_book), "--archive-sources", str(archive)) == 0
    assert not list(mp3_book.glob("*.mp3"))
    assert len(list((archive / mp3_book.name).glob("*.mp3"))) == 2
    assert (mp3_book / "Test Book.m4b").exists()


def test_batch_builds_then_skips(
    tmp_path: Path, make_tone: MakeTone, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    lib = tmp_path / "lib"
    for name in ("A - One", "B - Two"):
        (lib / name).mkdir(parents=True)
        make_tone(lib / name / "1.mp3", "1", 11)
    (lib / "empty").mkdir()
    assert run_main(str(lib), "--batch") == 0
    assert (lib / "A - One" / "One.m4b").exists() and (lib / "B - Two" / "Two.m4b").exists()
    capsys.readouterr()
    assert run_main(str(lib), "--batch") == 0
    assert capsys.readouterr().err.count("up to date") == 2


def test_batch_abs_layout(tmp_path: Path, make_tone: MakeTone, run_main: RunMain):
    lib, out = tmp_path / "lib", tmp_path / "out"
    (lib / "Ann Lee - Sky").mkdir(parents=True)
    make_tone(lib / "Ann Lee - Sky" / "1.mp3", "1", 11)
    assert (
        run_main(
            str(lib),
            "--batch",
            "--output-dir",
            str(out),
            "--layout",
            "abs",
            "--series",
            "Weather",
            "--series-part",
            "1",
        )
        == 0
    )
    assert (out / "Ann Lee" / "Weather" / "Sky" / "Sky.m4b").exists()


def test_report_finds_cut_files_and_damage(
    tmp_path: Path, make_tone: MakeTone, run_main: RunMain, capsys: pytest.CaptureFixture[str]
):
    d = tmp_path / "Cut"
    d.mkdir()
    make_tone(d / "1.mp3", "1", 12)  # ends mid-tone
    make_tone(d / "2.mp3", "1", 12)  # starts mid-tone
    # Corrupt a stretch of frames in the middle of file 2.
    data = bytearray((d / "2.mp3").read_bytes())
    mid = len(data) // 2
    data[mid : mid + 2000] = b"\0" * 2000
    (d / "2.mp3").write_bytes(bytes(data))
    assert run_main(str(d), "-n", "--report") == 0
    out = capsys.readouterr().out
    assert "1.mp3 ends mid-speech" in out and "next file starts mid-speech" in out
    assert "damaged frame" in out and "2.mp3:" in out


def test_abs_sync_chapters_waits_for_scan_then_fixes_stored_chapters(
    mp3_book: Path, run_main: RunMain, monkeypatch: pytest.MonkeyPatch
):
    assert run_main(str(mp3_book)) == 0
    out = mp3_book / "Test Book.m4b"
    size = out.stat().st_size
    stored = [
        {"id": 0, "start": 0, "end": 55, "title": "Chapter 1"},
        {"id": 1, "start": 58.3, "end": 98, "title": "Chapter 2"},
    ]
    sizes = iter([size - 1, size])  # first poll: the scan hasn't seen the new file
    posted: list[tuple[str, dict[str, Any] | None]] = []

    class Fake(AbsServer):
        @override
        def get(self, path: str, *, timeout: float = 60, **params: str) -> dict[str, Any]:
            if path.endswith("/search"):
                return {"book": [{"libraryItem": {"id": "li1"}}]}
            return {
                "id": "li1",
                "relPath": mp3_book.name,
                "isFile": False,
                "media": {
                    "chapters": stored,
                    "audioFiles": [{"metadata": {"filename": out.name, "size": next(sizes)}}],
                },
            }

        @override
        def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
            posted.append((path, body))
            return {"success": True}

    monkeypatch.setattr("time.sleep", lambda s: None)
    abs_sync_chapters(Fake("http://abs", {}, {"id": "lib"}), [out])
    assert posted[0][0] == "/api/items/li1/chapters"
    sent = (posted[0][1] or {})["chapters"]
    assert [c["title"] for c in sent] == ["01 Part One", "02 Part Two"]
    assert sent[1]["start"] == pytest.approx(55, abs=0.05)
    # Already matching: nothing is written.
    posted.clear()
    stored[:] = sent
    sizes = iter([size])
    abs_sync_chapters(Fake("http://abs", {}, {"id": "lib"}), [out])
    assert posted == []


def test_each_file_decoded_on_its_own(tmp_path: Path, run_main: RunMain):
    # WMA decoded across file joins gains two frames per boundary; the output
    # must hold exactly what each file decodes to by itself.
    d = tmp_path / "WMA Book"
    d.mkdir()
    files: list[Path] = []
    for i in (1, 2, 3):
        f = d / f"{i:02d}.wma"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={300 + 100 * i}:duration=7.3",
                "-ac",
                "2",
                "-c:a",
                "wmav2",
                str(f),
            ],
            check=True,
        )
        files.append(f)
    assert run_main(str(d)) == 0

    def pcm(path: Path) -> bytes:
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "2", "-"],
            check=True,
            capture_output=True,
        ).stdout

    assert pcm(d / "WMA Book.m4b") == b"".join(pcm(f) for f in files)
