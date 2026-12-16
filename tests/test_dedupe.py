"""Duplicate copies: telling the very same recording from other editions,
keeping the best copy, and carrying Audiobookshelf progress over to it."""

import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import RunMain, StartAbs, make_options

from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.library.duplicates import (
    confirm_dedupe,
    find_duplicates,
    plan_dedupe,
    same_recordings,
)

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


def ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def long_tone(out: Path, seconds: float, *, codec: str = "aac", **tags: str) -> Path:
    """A tone long enough to count as a whole book (copies under 10 min never
    count as the same recording); 8 kHz, so it's quick to make."""
    out.parent.mkdir(parents=True, exist_ok=True)
    enc = (
        ["-c:a", "libmp3lame", "-b:a", "16k"] if codec == "mp3" else ["-c:a", "aac", "-b:a", "16k"]
    )
    meta = [x for k, v in tags.items() for x in ("-metadata", f"{k}={v}")]
    fmt = ["-f", "mp4"] if out.suffix == ".m4b" else []
    ffmpeg("-f", "lavfi", "-i", f"sine=f=440:r=8000:d={seconds}", *enc, *meta, *fmt, out)
    return out


def with_chapters(src: Path, out: Path, cover: Path) -> Path:
    meta = out.with_suffix(".txt")
    meta.write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=330\ntitle=One\n"
        "[CHAPTER]\nTIMEBASE=1/1\nSTART=330\nEND=660\ntitle=Two\n"
    )
    ffmpeg("-i", src, "-i", meta, "-i", cover, "-map", "0:a", "-map", "2:v",
           "-map_chapters", "1", "-c", "copy", "-disposition:v:0", "attached_pic",
           "-f", "mp4", out)  # fmt: skip
    meta.unlink()
    return out


@pytest.fixture(scope="session")
def originals(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The library's files, made once and copied into each test's library."""
    from conftest import cover

    d = tmp_path_factory.mktemp("dedupe")
    echo = long_tone(d / "echo.m4a", 660, title="Echo", artist="Di Fox", album="Echo")
    big = cover(d / "cover.jpg", size=700)
    with_chapters(echo, d / "Echo.m4b", big)
    for n in (1, 2):
        long_tone(d / f"{n:02}.mp3", 330, codec="mp3", title=f"Echo {n}", artist="Di Fox",
                  album="Echo", track=str(n))  # fmt: skip
    long_tone(d / "River.m4b", 660, title="River", artist="Ann Lee", album="River")
    long_tone(d / "River long.m4b", 720, title="River", artist="Ann Lee", album="River")
    return d


@pytest.fixture
def root(tmp_path: Path, originals: Path) -> Path:
    """Two copies of Echo, the very same recording: one .m4b with chapters
    and a cover, one folder of MP3s. Two editions of River, of different
    lengths."""
    root = tmp_path / "Audiobooks"
    for src, rel in (
        ("Echo.m4b", "Di Fox/Echo/Echo.m4b"),
        ("01.mp3", "Di Fox/Echo (Unabridged)/01.mp3"),
        ("02.mp3", "Di Fox/Echo (Unabridged)/02.mp3"),
        ("River.m4b", "Ann Lee/River/River.m4b"),
        ("River long.m4b", "Ann Lee/River (Dramatized)/River.m4b"),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(originals / src, root / rel)
    return root


def groups_of(root: Path):
    groups = find_duplicates(audit_library(root), root)
    return {tuple(c.label for c in g): g for g in groups}


def test_same_recording_and_other_editions(root: Path):
    groups = groups_of(root)
    assert set(groups) == {
        ("Ann Lee/River", "Ann Lee/River (Dramatized)"),
        ("Di Fox/Echo", "Di Fox/Echo (Unabridged)"),
    }
    assert same_recordings(groups["Di Fox/Echo", "Di Fox/Echo (Unabridged)"])
    assert not same_recordings(groups["Ann Lee/River", "Ann Lee/River (Dramatized)"])


def test_keeps_the_copy_with_chapters_and_cover(root: Path):
    [d] = plan_dedupe(list(groups_of(root).values()))
    assert d.keep.label == "Di Fox/Echo"
    assert [c.label for c in d.drop] == ["Di Fox/Echo (Unabridged)"]


def test_audit_lists_them(run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]):
    assert run_main(str(root), "--audit") == 0
    out = capsys.readouterr().out
    assert "Possible duplicates (same title, or same length and a similar title): 2, 1 with" in out
    assert "= Di Fox/Echo (Unabridged)  (0:11:00" in out
    assert "- Ann Lee/River (Dramatized)  (0:12:00" in out


def test_without_a_terminal_nothing_moves_unless_yes(
    run_main: RunMain, root: Path, capsys: pytest.CaptureFixture[str]
):
    before = sorted(p.relative_to(root) for p in root.rglob("*"))
    assert run_main(str(root), "--dedupe") == 0
    assert "skipped: not asked (no terminal)" in capsys.readouterr().err
    assert run_main(str(root), "--dedupe", "--yes", "-n") == 0
    assert sorted(p.relative_to(root) for p in root.rglob("*")) == before


def test_moves_the_other_copy_away(run_main: RunMain, root: Path):
    assert run_main(str(root), "--dedupe", "--yes") == 0
    dupes = root / "_replaced" / "_duplicates"
    assert sorted(p.name for p in (dupes / "Di Fox" / "Echo (Unabridged)").iterdir()) == [
        "01.mp3",
        "02.mp3",
    ]
    assert not (root / "Di Fox" / "Echo (Unabridged)").exists()
    assert (root / "Di Fox" / "Echo" / "Echo.m4b").exists()
    # Other editions stay.
    assert (root / "Ann Lee" / "River" / "River.m4b").exists()
    assert (root / "Ann Lee" / "River (Dramatized)" / "River.m4b").exists()


def test_a_number_keeps_that_copy(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    [d] = plan_dedupe(list(groups_of(root).values()))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    args = make_options(yes=False, dry_run=False)
    assert confirm_dedupe(d, 1, 1, args)
    assert d.keep.label == "Di Fox/Echo (Unabridged)"
    assert [c.label for c in d.drop] == ["Di Fox/Echo"]


def test_progress_moves_to_the_kept_copy(run_main: RunMain, root: Path, fake_abs: StartAbs):
    fake = fake_abs(root)
    fake.scan()
    gone = fake.item_at("Di Fox/Echo (Unabridged)")["id"]
    kept = fake.item_at("Di Fox/Echo")["id"]
    fake.progress[gone] = {"currentTime": 100.0, "progress": 0.15, "isFinished": False}
    fake.bookmarks.append({"libraryItemId": gone, "time": 42.0, "title": "here"})

    assert run_main(str(root), "--dedupe", "--yes", *fake.args()) == 0

    assert fake.progress[kept]["currentTime"] == 100.0
    assert {"libraryItemId": kept, "time": 42.0, "title": "here"} in fake.bookmarks
    assert gone not in fake.items
    assert not any(it["relPath"].startswith("_replaced/") for it in fake.items.values())


def test_the_kept_copys_own_progress_wins(run_main: RunMain, root: Path, fake_abs: StartAbs):
    fake = fake_abs(root)
    fake.scan()
    gone = fake.item_at("Di Fox/Echo (Unabridged)")["id"]
    kept = fake.item_at("Di Fox/Echo")["id"]
    fake.progress[gone] = {"currentTime": 100.0, "isFinished": False}
    fake.progress[kept] = {"currentTime": 30.0, "isFinished": False}
    assert run_main(str(root), "--dedupe", "--yes", *fake.args()) == 0
    assert fake.progress[kept]["currentTime"] == 30.0
