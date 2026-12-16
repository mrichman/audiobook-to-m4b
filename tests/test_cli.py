"""--version, --completion, and the man page."""

import importlib.util
from pathlib import Path

import pytest

from audiobook_to_m4b import options
from audiobook_to_m4b.constants import STATE_DIR

ROOT = Path(__file__).parent.parent


def test_version_names_each_tool_and_where_it_runs_from(monkeypatch, tmp_path):
    whisper = tmp_path / "whisper"
    on_path = {"ffmpeg": "/x/ffmpeg", "ffprobe": "/x/ffprobe"}
    monkeypatch.setattr(options.shutil, "which", on_path.get)
    monkeypatch.setattr(options, "ffmpeg_release", lambda: "9.1")
    monkeypatch.setattr(options, "whisper_version", lambda exe: "20250625")
    lines = options.version_report().splitlines()
    assert lines[0].startswith("audiobook-to-m4b ")
    assert lines[1].startswith("Python 3.")
    assert lines[2:] == [
        "FFmpeg 9.1 (/x/ffmpeg)",
        "Whisper: not found (needed for --chapter-titles narration)",
    ]
    monkeypatch.setattr(options.shutil, "which", lambda name: str(whisper))
    assert options.version_report(str(whisper)).endswith(f"Whisper 20250625 ({whisper})")


def test_version_says_when_ffmpeg_is_missing(monkeypatch):
    monkeypatch.setattr(options.shutil, "which", lambda name: None)
    report = options.version_report()
    assert "ffmpeg: not found on PATH" in report and "ffprobe: not found on PATH" in report


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_knows_options_and_choices(run_main, capsys, shell):
    with pytest.raises(SystemExit) as e:
        run_main("--completion", shell)
    assert e.value.code == 0
    script = capsys.readouterr().out
    assert "chapter-titles" in script and "dry-run" in script
    assert "author-title" in script  # --layout's choices


def load_manpage_script():
    spec = importlib.util.spec_from_file_location("manpage", ROOT / "scripts" / "manpage.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_man_page_is_current(patch_all):
    """man/audiobook-to-m4b.1 is generated from the options (just man)."""
    patch_all("STATE_DIR", STATE_DIR)  # the real default, which the help text names

    def body(text: str) -> str:
        return text.split("\n", 1)[1]  # past .TH, which holds the date

    committed = (ROOT / "man" / "audiobook-to-m4b.1").read_text(encoding="utf-8")
    assert body(committed) == body(load_manpage_script().render()), "run `just man`"
