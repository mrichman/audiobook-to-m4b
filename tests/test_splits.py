"""Books split across folders: finding them, what blocks a merge, merging, and
carrying Audiobookshelf progress over to the merged book."""

import subprocess
from pathlib import Path

import pytest
from conftest import FFprobe, MakeCover, MakeTone, RunMain, StartAbs

from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.library.splits import find_splits

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


def mp3(make_tone: MakeTone, out: Path, dur: float = 6, /, **tags: str) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = make_tone(out.with_suffix(".raw.mp3"), "1", dur)
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(raw), "-c", "copy", *meta, str(out)], check=True
    )
    raw.unlink()
    return out


def long_road(
    make_tone: MakeTone,
    parent: Path,
    names: tuple[str, str] = ("Long Road CD1", "Long Road CD2"),
    **tags: str,
):
    """A book in two part folders: two files, then one."""
    for name, count in zip(names, (2, 1)):
        for n in range(1, count + 1):
            mp3(
                make_tone,
                parent / name / f"{n:02}.mp3",
                title=f"{name} {n}",
                artist="Cy Moor",
                album="Long Road",
                **tags,
            )


@pytest.fixture
def root(tmp_path: Path, make_tone: MakeTone, make_cover: MakeCover) -> Path:
    root = tmp_path / "Audiobooks"
    long_road(make_tone, root / "Cy Moor")
    part1 = root / "Cy Moor" / "Long Road CD1"
    make_cover(part1 / "cover.jpg")
    (part1 / "booklet.pdf").write_bytes(b"%PDF-1.4\n")
    (part1 / "notes.txt").write_text("ripped\n")
    return root


def splits_of(root: Path):
    return find_splits(audit_library(root), root)


def test_finds_the_parts_and_where_they_go(root: Path):
    [sp] = splits_of(root)
    assert sp.blocker is None
    assert sp.base == "Long Road"
    assert sp.dest == root / "Cy Moor" / "Long Road"
    assert [(n, b.folder.name) for n, b in sp.parts] == [
        (1, "Long Road CD1"),
        (2, "Long Road CD2"),
    ]
    assert all(b.has("split") for _, b in sp.parts)


def test_bracketed_part_numbers(tmp_path: Path, make_tone: MakeTone):
    root = tmp_path / "Audiobooks"
    long_road(make_tone, root / "Cy Moor", names=("Long Road [01]", "Long Road [02]"))
    [sp] = splits_of(root)
    assert sp.blocker is None and sp.dest == root / "Cy Moor" / "Long Road"


def test_parts_in_their_book_folder_merge_there(tmp_path: Path, make_tone: MakeTone):
    root = tmp_path / "Audiobooks"
    long_road(make_tone, root / "Cy Moor" / "Long Road", names=("Part 1", "Part 2"))
    [sp] = splits_of(root)
    assert sp.blocker is None and sp.dest == root / "Cy Moor" / "Long Road"


def test_parts_in_a_series_folder_merge_into_their_own(tmp_path: Path, make_tone: MakeTone):
    root = tmp_path / "Audiobooks"
    series = root / "Cy Moor" / "Roads"
    long_road(make_tone, series)
    mp3(make_tone, series / "Short Road" / "01.mp3", title="Short Road", artist="Cy Moor")
    [sp] = splits_of(root)
    assert sp.blocker is None and sp.dest == series / "Long Road"


def test_a_missing_part_blocks(root: Path):
    (root / "Cy Moor" / "Long Road CD2").rename(root / "Cy Moor" / "Long Road CD3")
    [sp] = splits_of(root)
    assert sp.blocker and "parts 1, 3" in sp.blocker


def test_a_destination_with_audio_blocks(root: Path, make_tone: MakeTone):
    mp3(make_tone, root / "Cy Moor" / "Long Road" / "01.mp3", title="x", artist="Cy Moor")
    [sp] = splits_of(root)
    assert sp.blocker == "Cy Moor/Long Road already holds audio"


def test_a_damaged_part_blocks(root: Path):
    cut = root / "Cy Moor" / "Long Road CD2" / "02.m4b"
    cut.write_bytes(b"\x00\x00\x00\x20ftypM4B \x00\x00\x02\x00M4B isomiso2" + b"\0" * 64)
    [sp] = splits_of(root)
    assert sp.blocker and "Long Road CD2 needs attention first (damaged" in sp.blocker


def test_dry_run_changes_nothing(run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]):
    before = sorted(p.relative_to(root) for p in root.rglob("*"))
    assert run_main(str(root), "--audit", "--fix", "all", "-n") == 0
    assert sorted(p.relative_to(root) for p in root.rglob("*")) == before
    err = capsys.readouterr().err
    assert "Merge: 1 split book(s) to join" in err
    assert "Cy Moor/Long Road  <-  Long Road CD1, Long Road CD2" in err


def test_merge(run_main: RunMain, root: Path, ffprobe: FFprobe):
    assert run_main(str(root), "--audit", "--fix", "all") == 0
    book = root / "Cy Moor" / "Long Road"
    merged = book / "Long Road.m4b"
    info = ffprobe(merged)
    assert len(info["chapters"]) == 3
    assert float(info["format"]["duration"]) == pytest.approx(18, abs=0.3)
    assert info["format"]["tags"]["artist"] == "Cy Moor"
    # The part folders are gone: the documents kept with the book, the rest archived.
    assert sorted(p.name for p in (root / "Cy Moor").iterdir()) == ["Long Road"]
    assert (book / "booklet.pdf").exists()
    archive = root / "_replaced" / "Cy Moor"
    assert (archive / "Long Road CD1" / "01.mp3").exists()
    assert (archive / "Long Road CD1" / "notes.txt").exists()
    assert (archive / "Long Road CD2" / "01.mp3").exists()
    # The audit now sees one book, with nothing left to merge.
    assert splits_of(root) == []


def test_merge_carries_progress_and_bookmarks(
    run_main: RunMain, root: Path, fake_abs: StartAbs, capsys: pytest.CaptureFixture[str]
):
    fake = fake_abs(root)
    fake.scan()
    p1 = fake.item_at("Cy Moor/Long Road CD1")["id"]
    p2 = fake.item_at("Cy Moor/Long Road CD2")["id"]
    fake.progress[p1] = {"currentTime": 12.0, "isFinished": True}
    fake.progress[p2] = {"currentTime": 3.0, "isFinished": False}
    fake.bookmarks.append({"libraryItemId": p2, "time": 2.0, "title": "here"})

    assert run_main(str(root), "--audit", "--fix", "all", *fake.args()) == 0

    new = fake.item_at("Cy Moor/Long Road")
    # Part 2 starts 12 s into the merged book.
    assert fake.progress[new["id"]]["currentTime"] == pytest.approx(15, abs=0.2)
    assert fake.progress[new["id"]]["isFinished"] is False
    [bm] = [b for b in fake.bookmarks if b["libraryItemId"] == new["id"]]
    assert bm["time"] == pytest.approx(14, abs=0.2) and bm["title"] == "here"
    # The parts' entries, and those for the archived files, are gone.
    assert sorted(it["relPath"] for it in fake.items.values()) == ["Cy Moor/Long Road"]
    assert "took over the parts' progress (0:00:15) and 1 bookmark(s)" in capsys.readouterr().err


# ---- parts of different editions ----------------------------------------------


def retag_part2(make_tone: MakeTone, root: Path, rate: int = 22050, **tags: str) -> None:
    """Part 2 made again, with these tags (and sample rate)."""
    f = root / "Cy Moor" / "Long Road CD2" / "01.mp3"
    f.unlink()
    raw = make_tone(f.with_suffix(".raw.mp3"), "1", 6, rate=rate)
    base = {"title": "Long Road CD2 1", "artist": "Cy Moor", "album": "Long Road"}
    meta = [x for k, v in {**base, **tags}.items() for x in ("-metadata", f"{k}={v}")]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(raw), "-c", "copy", *meta, str(f)], check=True
    )
    raw.unlink()


def test_a_narrator_that_differs_blocks(root: Path, make_tone: MakeTone):
    retag_part2(make_tone, root, composer="Jo Kim")
    [sp] = splits_of(root)
    # Part 1 names no narrator: nothing to disagree with.
    assert sp.blocker is None
    for f in sorted((root / "Cy Moor" / "Long Road CD1").glob("*.mp3")):
        tmp = f.with_suffix(".tmp.mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-c", "copy", "-metadata",
                        "composer=Ann Lee", str(tmp)], check=True)  # fmt: skip
        tmp.replace(f)
    [sp] = splits_of(root)
    assert sp.blocker == (
        "the parts may be different editions (narrator 'Ann Lee' in part 1, 'Jo Kim' in "
        "part 2); --force merges them anyway"
    )


def test_a_different_album_or_sample_rate_blocks(root: Path, make_tone: MakeTone):
    retag_part2(make_tone, root, rate=44100, album="Short Road")
    [sp] = splits_of(root)
    assert sp.blocker and "album 'Long Road' in part 1, 'Short Road' in part 2" in sp.blocker
    assert "sample rate 22050 Hz in part 1, 44100 Hz in part 2" in sp.blocker


def test_part_numbers_and_extra_names_in_tags_are_one_edition(root: Path, make_tone: MakeTone):
    retag_part2(make_tone, root, album="Long Road, Part 2", artist="Cy Moor, Jo Kim")
    [sp] = splits_of(root)
    assert sp.blocker is None


def test_force_merges_different_editions(
    run_main: RunMain, root: Path, make_tone: MakeTone, capsys: pytest.CaptureFixture[str]
):
    retag_part2(make_tone, root, publisher="Other House")
    for f in sorted((root / "Cy Moor" / "Long Road CD1").glob("*.mp3")):
        tmp = f.with_suffix(".tmp.mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-c", "copy", "-metadata",
                        "publisher=First House", str(tmp)], check=True)  # fmt: skip
        tmp.replace(f)
    assert run_main(str(root), "--audit", "--fix", "all") == 0
    out = capsys.readouterr()
    assert "not merged: the parts may be different editions (publisher" in out.out
    assert not (root / "Cy Moor" / "Long Road").exists()
    assert run_main(str(root), "--audit", "--fix", "all", "--force") == 0
    assert "merging despite: publisher 'First House' in part 1" in capsys.readouterr().out
    assert (root / "Cy Moor" / "Long Road" / "Long Road.m4b").exists()
