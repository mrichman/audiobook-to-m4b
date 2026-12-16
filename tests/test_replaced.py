"""The library's _replaced/ folder: --restore puts files back, --purge-replaced
deletes old ones."""

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import FFprobe, MakeTone, RunMain
from test_library import tagged

from audiobook_to_m4b.archive import MOVES_LOG

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


def codec(ffprobe: FFprobe, path: Path) -> str:
    return next(s for s in ffprobe(path)["streams"] if s["codec_type"] == "audio")["codec_name"]


def log(root: Path) -> list[dict[str, Any]]:
    text = (root / "_replaced" / MOVES_LOG).read_text(encoding="utf-8")
    return [json.loads(ln) for ln in text.splitlines()]


@pytest.fixture
def root(tmp_path: Path, make_tone: MakeTone) -> Path:
    root = tmp_path / "Audiobooks"
    (root / "Jo Kim" / "Saturn").mkdir(parents=True)
    tagged(make_tone, root / "Jo Kim" / "Saturn" / "Saturn.m4b", title="Saturn",
           artist="Jo Kim", container_mp3=True)  # fmt: skip
    notes = root / "Fay Hill" / "Lost Notes"
    notes.mkdir(parents=True)
    (notes / "info.nfo").write_text("nothing here\n")
    return root


def test_fix_is_logged_and_restored(
    run_main: RunMain, root: Path, ffprobe: FFprobe, capsys: pytest.CaptureFixture[str]
):
    book = root / "Jo Kim" / "Saturn" / "Saturn.m4b"
    assert run_main(str(root), "--fix") == 0
    assert codec(ffprobe, book) == "alac"
    [entry] = log(root)
    assert entry["from"] == "Jo Kim/Saturn/Saturn.m4b" and entry["to"] == entry["from"]
    capsys.readouterr()
    # The ALAC file is where the old one goes back: not without --force.
    assert run_main(str(root), "--restore", "Jo Kim/Saturn") == 1
    assert "is there already (--force" in capsys.readouterr().err
    assert run_main(str(root), "--restore", "Jo Kim/Saturn", "-n", "--force") == 0
    assert codec(ffprobe, book) == "alac"  # a dry run changes nothing
    assert run_main(str(root), "--restore", "Jo Kim/Saturn", "--force") == 0
    assert codec(ffprobe, book) == "mp3"
    # The ALAC copy went to _replaced/, so the restore can be undone the same way.
    assert codec(ffprobe, root / "_replaced" / "Jo Kim" / "Saturn" / "Saturn.m4b") == "alac"
    assert run_main(str(root), "--restore", "Jo Kim/Saturn", "--force") == 0
    assert codec(ffprobe, book) == "alac"


def test_a_cleaned_folder_comes_back_whole(run_main: RunMain, root: Path):
    assert run_main(str(root), "--clean") == 0
    assert not (root / "Fay Hill").exists()
    assert run_main(str(root), "--restore", str(root / "Fay Hill")) == 0  # absolute paths too
    assert (root / "Fay Hill" / "Lost Notes" / "info.nfo").read_text() == "nothing here\n"
    assert not (root / "_replaced" / "_clean").exists()  # emptied folders are removed


def test_one_file_from_an_archived_folder(run_main: RunMain, root: Path):
    (root / "Fay Hill" / "Lost Notes" / "cover.jpg").write_text("x")
    assert run_main(str(root), "--clean") == 0
    assert run_main(str(root), "--restore", "Fay Hill/Lost Notes/cover.jpg") == 0
    assert (root / "Fay Hill" / "Lost Notes" / "cover.jpg").exists()
    assert not (root / "Fay Hill" / "Lost Notes" / "info.nfo").exists()
    assert (root / "_replaced" / "_clean" / "Fay Hill" / "Lost Notes" / "info.nfo").exists()


def test_files_archived_before_the_log(run_main: RunMain, root: Path):
    """Older archives have no log: put back by their path, without _duplicates/."""
    old = root / "_replaced" / "_duplicates" / "Ann Lee" / "Sky"
    old.mkdir(parents=True)
    (old / "01.mp3").write_bytes(b"x")
    assert run_main(str(root), "--restore", "Ann Lee") == 0
    assert (root / "Ann Lee" / "Sky" / "01.mp3").read_bytes() == b"x"


def test_restore_by_its_path_in_replaced(run_main: RunMain, root: Path):
    assert run_main(str(root), "--clean") == 0
    assert run_main(str(root), "--restore", "_replaced/_clean/Fay Hill") == 0
    assert (root / "Fay Hill" / "Lost Notes" / "info.nfo").exists()


def test_nothing_to_restore(run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]):
    assert run_main(str(root), "--restore", "Nobody") == 1
    assert "nothing in _replaced/ came from Nobody" in capsys.readouterr().err


def age(path: Path, days: float) -> None:
    """Make a logged move days old."""
    arc = path / "_replaced"
    entries = [json.loads(ln) for ln in (arc / MOVES_LOG).read_text().splitlines()]
    for e in entries:
        e["t"] -= days * 86400
    (arc / MOVES_LOG).write_text("".join(json.dumps(e) + "\n" for e in entries))


def test_purge_deletes_only_old_items(
    run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(root), "--clean") == 0
    age(root, 40)
    assert run_main(str(root), "--fix") == 0  # archived today
    failed = root / "_replaced" / "_failed"
    failed.mkdir()
    (failed / "failed.json").write_text("{}")
    old = time.time() - 90 * 86400
    os.utime(failed / "failed.json", (old, old))
    capsys.readouterr()

    assert run_main(str(root), "--purge-replaced", "30", "-n") == 0
    assert "Purge: 1 item(s) in _replaced/ archived more than 30 day(s) ago" in (
        capsys.readouterr().err
    )
    assert (root / "_replaced" / "_clean" / "Fay Hill").exists()
    # Without a terminal it doesn't ask, and doesn't delete.
    assert run_main(str(root), "--purge-replaced", "30") == 0
    assert "add --yes to delete them" in capsys.readouterr().err
    assert (root / "_replaced" / "_clean" / "Fay Hill").exists()

    assert run_main(str(root), "--purge-replaced", "30", "--yes") == 0
    assert not (root / "_replaced" / "_clean").exists()
    assert (root / "_replaced" / "Jo Kim" / "Saturn" / "Saturn.m4b").exists()
    assert (failed / "failed.json").exists()  # failure records stay
    assert [e["from"] for e in log(root)] == ["Jo Kim/Saturn/Saturn.m4b"]


def test_restore_and_purge_work_alone(run_main: RunMain, root: Path):
    with pytest.raises(SystemExit):
        run_main(str(root), "--restore", "x", "--fix")
    with pytest.raises(SystemExit):
        run_main(str(root), "--restore", "x", "--purge-replaced", "3")
