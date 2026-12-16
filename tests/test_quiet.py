"""--quiet, and when --notify sends its summary (--notify-on)."""

import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MakeTone, RunMain

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


@pytest.fixture
def downloads(tmp_path: Path, make_tone: MakeTone) -> Path:
    lib = tmp_path / "downloads"
    for name in ("A - One", "B - Two"):
        (lib / name).mkdir(parents=True)
        make_tone(lib / name / "1.mp3", "1", 11)
    return lib


@pytest.fixture
def notified(tmp_path: Path) -> tuple[str, Callable[[], list[str]]]:
    """A --notify command that writes each notification's title to a file;
    returns (the command, a function reading the titles sent so far)."""
    sent = tmp_path / "sent.txt"
    script = f"import sys; open({str(sent)!r}, 'a').write(sys.argv[1] + '\\n')"
    cmd = shlex.join([sys.executable, "-c", script])
    return cmd, lambda: sent.read_text().splitlines() if sent.exists() else []


def test_quiet_batch_shows_only_what_was_done(
    run_main: RunMain, downloads: Path, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(downloads), "--batch", "--quiet") == 0
    out = capsys.readouterr()
    assert (downloads / "A - One" / "One.m4b").exists()
    # What was written, but no plans.
    assert out.out.count("Wrote ") == 2 and "Output:" not in out.out
    for chatter in ("Found 2 book folder", "Scanning", "Encoding", "checks passed", "==="):
        assert chatter not in out.err
    assert "Batch: 2 written, 0 failed, 0 skipped" in out.err


def test_quiet_batch_with_nothing_to_do_prints_nothing(
    run_main: RunMain, downloads: Path, capsys: pytest.CaptureFixture[str]
):
    assert run_main(str(downloads), "--batch") == 0
    capsys.readouterr()
    assert run_main(str(downloads), "--batch", "-q") == 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""
    # Without --quiet the skips are listed as before.
    assert run_main(str(downloads), "--batch") == 0
    assert capsys.readouterr().err.count("up to date") == 2


def test_quiet_still_shows_failures(
    run_main: RunMain, downloads: Path, capsys: pytest.CaptureFixture[str]
):
    bad = downloads / "C - Bad"
    bad.mkdir()
    (bad / "1.mp3").write_bytes(b"not audio at all" * 100)
    assert run_main(str(downloads), "--batch", "-q") == 1
    err = capsys.readouterr().err
    assert "Batch: 2 written, 1 failed" in err
    assert "failed: C - Bad:" in err


def test_notify_on_change_skips_runs_with_nothing_new(
    run_main: RunMain, downloads: Path, notified: tuple[str, Callable[[], list[str]]]
):
    cmd, sent = notified
    assert run_main(str(downloads), "--batch", "-q", "--notify", cmd) == 0
    assert sent() == ["audiobook-to-m4b: batch finished"]
    assert run_main(str(downloads), "--batch", "-q", "--notify", cmd) == 0
    assert len(sent()) == 1  # nothing built, nothing failed: no message
    assert run_main(str(downloads), "--batch", "--notify", cmd, "--notify-on", "always") == 0
    assert len(sent()) == 2


def test_notify_on_failure(
    run_main: RunMain, downloads: Path, notified: tuple[str, Callable[[], list[str]]]
):
    cmd, sent = notified
    args = ["--batch", "-q", "--notify", cmd, "--notify-on", "failure"]
    assert run_main(str(downloads), *args) == 0
    assert sent() == []  # all written: no message
    bad = downloads / "C - Bad"
    bad.mkdir()
    (bad / "1.mp3").write_bytes(b"not audio at all" * 100)
    assert run_main(str(downloads), *args) == 1
    assert sent() == ["audiobook-to-m4b: batch finished, 1 failed"]
