"""The options and the Options they make, --version, --completion, and the man page."""

import argparse
import dataclasses
import importlib.util
import platform
import shutil
import typing
from pathlib import Path

import pytest
from conftest import PatchAll, RunMain

from audiobook_to_m4b import options
from audiobook_to_m4b.constants import STATE_DIR

ROOT = Path(__file__).parent.parent


def test_version_names_each_tool_and_where_it_runs_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    whisper = tmp_path / "whisper"
    on_path = {"ffmpeg": "/x/ffmpeg", "ffprobe": "/x/ffprobe"}
    monkeypatch.setattr(shutil, "which", on_path.get)
    monkeypatch.setattr(options, "ffmpeg_release", lambda: "9.1")
    monkeypatch.setattr(options, "whisper_version", lambda exe: "20250625")
    lines = options.version_report().splitlines()
    assert lines[0].startswith("audiobook-to-m4b ")
    assert lines[1].startswith("Python 3.")
    assert lines[2:] == [
        "FFmpeg 9.1 (/x/ffmpeg)",
        "Whisper: not found (needed for --chapter-titles narration)",
    ]
    monkeypatch.setattr(shutil, "which", lambda name: str(whisper))
    assert options.version_report(str(whisper)).endswith(f"Whisper 20250625 ({whisper})")


@pytest.mark.parametrize(
    ("free_threaded", "gil", "says"),
    [
        (False, True, ""),
        (True, False, " free-threaded, no GIL"),
        (True, True, " free-threaded, but the GIL is on"),
    ],
)
def test_version_says_whether_python_runs_without_the_gil(
    monkeypatch: pytest.MonkeyPatch, free_threaded: bool, gil: bool, says: str
):
    import sys
    import sysconfig

    monkeypatch.setattr(shutil, "which", {"ffmpeg": "/x/ffmpeg", "ffprobe": "/x/ffprobe"}.get)
    monkeypatch.setattr(options, "ffmpeg_release", lambda: "9.1")
    monkeypatch.setattr(sysconfig, "get_config_var", lambda name: int(free_threaded))
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: gil)
    python = options.version_report().splitlines()[1]
    assert python.startswith(f"Python {platform.python_version()}{says}")
    assert python.endswith(f" ({sys.executable})")


def test_version_says_when_ffmpeg_is_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    report = options.version_report()
    assert "ffmpeg: not found on PATH" in report and "ffprobe: not found on PATH" in report


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_knows_options_and_choices(
    run_main: RunMain, capsys: pytest.CaptureFixture[str], shell: str
):
    with pytest.raises(SystemExit) as e:
        run_main("--completion", shell)
    assert e.value.code == 0
    script = capsys.readouterr().out
    assert "chapter-titles" in script and "dry-run" in script
    assert "author-title" in script  # --layout's choices


def option_help(text: str, flag: str) -> str:
    """One option's entry in --help, its wrapped lines joined."""
    entry = text.split(f"\n  {flag}", 1)[1].split("\n  -", 1)[0]
    return " ".join(entry.split())


def test_help_names_only_defaults_that_say_something(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("COLUMNS", "80")
    text = options.build_parser().format_help()
    # An off switch's True default read as if it were on, and None and False said nothing.
    for flag in ("--no-verify", "--no-replace-existing", "-f, --force", "--output-dir", "--title"):
        assert "default" not in option_help(text, flag), flag
    # Said once, where the help already gives it.
    assert option_help(text, "-o, --output").count("default") == 1
    assert option_help(text, "--cores").count("default") == 1
    # Real values still shown, including where the help says "default options".
    assert "(default: flat)" in option_help(text, "--layout")
    assert "(default: 1)" in option_help(text, "-j, --jobs")
    assert "(default: ~/.config/audiobook-to-m4b.toml)" in option_help(text, "--config")


def load_manpage_script():
    spec = importlib.util.spec_from_file_location("manpage", ROOT / "scripts" / "manpage.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_man_page_is_current(patch_all: PatchAll):
    """man/audiobook-to-m4b.1 is generated from the options (just man)."""
    patch_all("STATE_DIR", STATE_DIR)  # the real default, which the help text names

    def body(text: str) -> str:
        return text.split("\n", 1)[1]  # past .TH, which holds the date

    committed = (ROOT / "man" / "audiobook-to-m4b.1").read_text(encoding="utf-8")
    assert body(committed) == body(load_manpage_script().render()), "run `just man`"


def literal_values(tp: object) -> set[object]:
    """The values a Literal type (or a union holding one) allows."""
    if typing.get_origin(tp) is typing.Literal:
        return set(typing.get_args(tp))
    return set[object]().union(*(literal_values(t) for t in typing.get_args(tp)))


def test_options_match_the_parser():
    """Every option has a field and every field an option (bar the internal
    ones), and a field's Literal allows exactly the option's choices."""
    skip = {"help", "version", "completion", argparse.SUPPRESS}  # they print and exit
    actions = {a.dest: a for a in options.build_parser()._actions if a.dest not in skip}
    fields = {f.name for f in dataclasses.fields(options.Options)}
    assert fields - set(options.INTERNAL_FIELDS) == set(actions)
    hints = typing.get_type_hints(options.Options)
    for dest, action in actions.items():
        if action.choices is None or dest == "region":  # region: Audible's list, as str
            continue
        assert literal_values(hints[dest]) == set(action.choices), dest


def test_options_are_frozen():
    o = options.parse_args([".", "--config", "/nonexistent/config.toml"])
    with pytest.raises(dataclasses.FrozenInstanceError):
        o.force = True  # pyright: ignore[reportAttributeAccessIssue]  # ty: ignore[invalid-assignment]
    assert dataclasses.replace(o, force=True).force
