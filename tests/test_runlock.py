"""One run at a time per folder (runlock.py), and what the command does when
another run has its folders."""

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import IO

import pytest
from conftest import RunMain

from audiobook_to_m4b import runlock
from audiobook_to_m4b.output import ExitCode
from audiobook_to_m4b.runlock import Busy, folder_lock


@pytest.fixture
def other_run() -> Iterator[list[IO[str]]]:
    """Locks as another process holds them: a file under its pid, flocked
    through its own open file (flock(2) locks belong to the open file, so this
    process's own locks conflict with them as another process's would)."""
    held: list[IO[str]] = []
    yield held
    for f in held:
        f.close()


def hold(held: list[IO[str]], *folders: Path, pid: int = 1) -> Path:
    d = runlock.locks_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{pid}-test.json"
    f = path.open("w", encoding="utf-8")
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    json.dump(
        {
            "pid": pid,
            "computer": "nas",
            "started": "2026-12-16 03:00",
            "command": "audiobook-to-m4b /downloads --batch",
            "folders": [str(p.resolve()) for p in folders],
        },
        f,
    )
    f.flush()
    held.append(f)
    return path


@pytest.mark.parametrize("where", [".", "Author/Title", ".."])
def test_a_folder_another_run_holds_is_busy(tmp_path: Path, other_run: list[IO[str]], where: str):
    """The same folder, one inside it, or one above it."""
    library = tmp_path / "library"
    (library / "Author" / "Title").mkdir(parents=True)
    hold(other_run, library)
    with pytest.raises(Busy) as e, folder_lock([library / where]):
        pass
    msg = str(e.value)
    assert "pid 1 on nas, since 2026-12-16 03:00" in msg
    assert "`audiobook-to-m4b /downloads --batch`" in msg


def test_unrelated_folders_go_ahead_side_by_side(tmp_path: Path, other_run: list[IO[str]]):
    (tmp_path / "library").mkdir()
    (tmp_path / "library-2").mkdir()  # a name that starts the same isn't inside it
    hold(other_run, tmp_path / "library")
    with folder_lock([tmp_path / "library-2"]):
        assert len(list(runlock.locks_dir().glob("*.json"))) == 2
    assert len(list(runlock.locks_dir().glob("*.json"))) == 1  # ours removed, theirs kept


def test_a_lock_nobody_holds_is_removed_and_taken(tmp_path: Path, other_run: list[IO[str]]):
    """A run that crashed leaves its file, but the system let go of its flock."""
    stale = hold(other_run, tmp_path)
    other_run.pop().close()
    with folder_lock([tmp_path]):
        assert not stale.exists()


def test_a_run_can_take_a_lock_inside_its_own(tmp_path: Path):
    with folder_lock([tmp_path]), folder_lock([tmp_path / "Author"]):
        pass
    assert not list(runlock.locks_dir().glob("*.json"))


def test_released_after_an_error(tmp_path: Path):
    with pytest.raises(RuntimeError), folder_lock([tmp_path]):
        raise RuntimeError
    assert not list(runlock.locks_dir().glob("*.json"))


def test_a_killed_process_leaves_the_folder_free(tmp_path: Path):
    """A real second process: its lock turns this one away until it's killed."""
    code = textwrap.dedent(
        f"""
        import sys, time
        from pathlib import Path
        from audiobook_to_m4b import runlock
        runlock.STATE_DIR = Path({str(tmp_path / "state")!r})
        with runlock.folder_lock([Path({str(tmp_path)!r})]):
            print("locked", flush=True)
            time.sleep(60)
        """
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout and proc.stdout.readline() == "locked\n"
        with pytest.raises(Busy, match=f"pid {proc.pid} "), folder_lock([tmp_path]):
            pass
    finally:
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
    with folder_lock([tmp_path]):
        pass


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A library folder, and ffmpeg and ffprobe 'on PATH' (nothing gets to run them)."""
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    lib = tmp_path / "library"
    lib.mkdir()
    return lib


def test_busy_exits_75_and_says_why(
    run_main: RunMain,
    library: Path,
    other_run: list[IO[str]],
    capsys: pytest.CaptureFixture[str],
):
    hold(other_run, library)
    assert run_main(str(library), "--batch") == ExitCode.BUSY == 75
    assert "another run is already working on" in capsys.readouterr().err


def test_busy_quiet_prints_nothing_and_succeeds(
    run_main: RunMain,
    library: Path,
    other_run: list[IO[str]],
    capsys: pytest.CaptureFixture[str],
):
    """The hourly scheduled run that finds the last one still going: a NAS
    scheduler would report any status but 0 as a failure."""
    hold(other_run, library)
    assert run_main(str(library), "--batch", "--quiet") == ExitCode.OK
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "argv",
    [
        ["--batch", "--output-dir", "{lib}"],  # writes into the library
        ["--audit", "--fix"],
        ["--audit", "--clean"],
        ["--restore", "_replaced"],
    ],
)
def test_runs_that_change_files_take_the_lock(
    run_main: RunMain, library: Path, other_run: list[IO[str]], argv: list[str]
):
    downloads = library.parent / "downloads"
    downloads.mkdir()
    hold(other_run, library)
    start = downloads if argv[0] == "--batch" else library
    argv = [a.format(lib=library) for a in argv]
    assert run_main(str(start), *argv) == ExitCode.BUSY


@pytest.mark.parametrize("argv", [["--audit"], ["--audit", "--fix", "--dry-run"]])
def test_reports_and_dry_runs_go_ahead(
    run_main: RunMain, library: Path, other_run: list[IO[str]], argv: list[str]
):
    hold(other_run, library)
    assert run_main(str(library), *argv) == ExitCode.OK
