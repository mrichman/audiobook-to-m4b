"""--debug shows each external command, ready to paste into a shell."""

import re
import shlex
import subprocess
from pathlib import Path

import pytest
from conftest import MakeTone, RunMain

from audiobook_to_m4b import output

pytestmark = pytest.mark.ffmpeg  # every test here runs ffmpeg


@pytest.fixture
def book(tmp_path: Path, make_tone: MakeTone) -> Path:
    d = tmp_path / "Jane Author - Debug Book"
    d.mkdir()
    for i in (1, 2):
        make_tone(d / f"0{i}.mp3", "1", 3)
    return d


def test_debug_shows_each_command_and_how_it_ended(
    book: Path,
    run_main: RunMain,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(output, "debug", False)  # main() turns it on; undone after the test
    assert run_main(str(book), "--dry-run", "--debug") == 0
    err = capsys.readouterr().err
    started = re.findall(r"^\+ \[(\d+)\] (.+)$", err, re.MULTILINE)
    ended = re.findall(r"^  \[(\d+)\] (\S+): exit (\d+), [\d.]+ s$", err, re.MULTILINE)
    assert started and {n for n, _ in started} == {n for n, _, _ in ended}
    assert all(rc == "0" for _, _, rc in ended)
    # The first is an ffprobe of a file whose name has spaces (of either file:
    # they're probed side by side); pasted into a shell, it runs.
    first = started[0][1]
    assert first.startswith("ffprobe ")
    # the point: a shell runs it as printed
    assert subprocess.run(first, shell=True, capture_output=True, check=False).returncode == 0  # noqa: S602
    assert shlex.split(first)[-1] in {str(book / "01.mp3"), str(book / "02.mp3")}


def test_no_trace_without_debug(
    book: Path,
    run_main: RunMain,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(output, "debug", False)
    assert run_main(str(book), "--dry-run") == 0
    assert "+ [" not in capsys.readouterr().err
