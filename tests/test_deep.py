"""--audit --deep: damage inside files that open, found by decoding them."""

from pathlib import Path
from typing import Any

import pytest
from conftest import MakeTone, PatchAll, RunMain

from audiobook_to_m4b.library.audit import LibBook, audit_library

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


def codes(books: list[LibBook], root: Path, rel: str) -> dict[str, str]:
    b = next(b for b in books if b.folder == root / rel)
    return dict(b.problems)


@pytest.fixture
def root(tmp_path: Path, make_tone: MakeTone) -> Path:
    root = tmp_path / "Audiobooks"
    for rel in ("Ann Lee/Good", "Bo Day/Cut", "Cy Moor/Glitch"):
        (root / rel).mkdir(parents=True)
    make_tone(root / "Ann Lee/Good/Good.m4b", "1", 12, codec="aac",
              extra=["-f", "mp4", "-movflags", "+faststart"])  # fmt: skip
    # The header (moov first) gives 12 s; the download stopped halfway.
    cut = make_tone(root / "Bo Day/Cut/Cut.m4b", "1", 12, codec="aac",
                    extra=["-f", "mp4", "-movflags", "+faststart"])  # fmt: skip
    data = cut.read_bytes()
    cut.write_bytes(data[: len(data) // 2])
    # Zeroed frames in the middle of an MP3.
    glitch = make_tone(root / "Cy Moor/Glitch/01.mp3", "1", 12)
    data = bytearray(glitch.read_bytes())
    mid = len(data) // 2
    data[mid : mid + 2000] = b"\0" * 2000
    glitch.write_bytes(bytes(data))
    return root


def test_plain_audit_misses_damage_inside_files(root: Path):
    books = audit_library(root)
    assert "corrupt" not in codes(books, root, "Bo Day/Cut")
    assert "damaged" not in codes(books, root, "Bo Day/Cut")
    assert "corrupt" not in codes(books, root, "Cy Moor/Glitch")


def test_deep_finds_cut_and_damaged_audio(root: Path):
    books = audit_library(root, deep=True)
    assert "corrupt" not in codes(books, root, "Ann Lee/Good")
    cut = codes(books, root, "Bo Day/Cut")["corrupt"]
    assert cut.startswith("Cut.m4b: stops at 0:00:0") and "of 0:00:12" in cut
    assert "decode error(s)" in codes(books, root, "Cy Moor/Glitch")["corrupt"]


def test_results_are_remembered_until_a_file_changes(
    root: Path, patch_all: PatchAll, make_tone: MakeTone
):
    audit_library(root, deep=True)
    decoded: list[str] = []

    def counting(path: Path) -> dict[str, Any]:
        decoded.append(path.name)
        return {"decoded": 12.0, "errors": 0, "first": "", "rc": 0}

    patch_all("decode_check", counting)
    books = audit_library(root, deep=True)
    assert decoded == []  # all remembered
    assert "corrupt" in codes(books, root, "Bo Day/Cut")
    # Downloaded again: decoded again, and fine now.
    make_tone(root / "Bo Day/Cut/Cut.m4b", "1", 12, codec="aac", extra=["-f", "mp4", "-y"])
    books = audit_library(root, deep=True)
    assert decoded == ["Cut.m4b"]
    assert "corrupt" not in codes(books, root, "Bo Day/Cut")


def test_deep_in_the_report(run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]):
    assert run_main(str(root), "--deep") == 0  # --deep turns on --audit
    out = capsys.readouterr()
    assert "Damaged audio inside files that open (found by --deep); download it again: 2" in out.out
    assert "Decoding 3 file(s) to the end for --deep" in out.err


def test_only_limits_the_decoding(
    run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(root), "--deep", "--only", "glitch") == 0
    assert "Decoding 1 file(s) to the end for --deep" in capsys.readouterr().err
