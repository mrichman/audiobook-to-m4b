"""What the program prints where, and how it exits."""

from pathlib import Path

import pytest
from conftest import RunMain

from audiobook_to_m4b import output
from audiobook_to_m4b.output import ExitCode


@pytest.mark.parametrize("quiet", [False, True])
def test_quiet_keeps_results_warnings_and_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], quiet: bool
):
    monkeypatch.setattr(output, "quiet", quiet)
    output.result("the plan")
    output.say("reading files")
    output.say("Which edition?", always=True)
    output.note("a note")
    output.warn("a warning")
    output.error("a failure")
    out, err = capsys.readouterr()
    assert out == "the plan\n"
    progress = "" if quiet else "reading files\n"
    notes = "" if quiet else "note: a note\n"
    assert err == f"{progress}Which edition?\n{notes}warning: a warning\nerror: a failure\n"


def test_trace_only_with_debug(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(output, "debug", False)
    output.trace("+ [1] ffprobe x")
    monkeypatch.setattr(output, "debug", True)
    output.trace("+ [2] ffprobe y")
    assert capsys.readouterr().err == "+ [2] ffprobe y\n"


def test_exit_codes_are_stable():
    # Scripts depend on these; the README lists them.
    assert {c.name: int(c) for c in ExitCode} == {
        "OK": 0,
        "FAILED": 1,
        "USAGE": 2,
        "BUSY": 75,
        "INTERRUPTED": 130,
    }


def test_a_missing_folder_is_a_usage_error(
    run_main: RunMain,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("shutil.which", lambda name: None)  # even without FFmpeg
    assert run_main(str(tmp_path / "nowhere")) == ExitCode.USAGE
    assert "is not a directory" in capsys.readouterr().err


def test_bad_options_exit_as_usage_errors(run_main: RunMain, tmp_path: Path):
    with pytest.raises(SystemExit) as e:
        run_main(str(tmp_path), "--audio", "mp3")
    assert e.value.code == ExitCode.USAGE
