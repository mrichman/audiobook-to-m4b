"""Shared fixtures: test audio and covers made with ffmpeg, and ways to run the program."""

import importlib
import io
import pkgutil
import subprocess
from pathlib import Path

import pytest

import audiobook_to_m4b
from audiobook_to_m4b.cli import main

# Every module of the package (not __main__, which would run the program).
MODULES = [
    importlib.import_module(info.name)
    for info in pkgutil.walk_packages(audiobook_to_m4b.__path__, "audiobook_to_m4b.")
    if not info.name.endswith("__main__")
]


@pytest.fixture
def patch_all(monkeypatch):
    """Replace a function or value in every module that refers to it by name.

    A module that does `from .audible import audible_get` holds its own
    reference, so patching only the defining module would miss its callers.
    """

    def patch(name: str, value) -> None:
        hits = [mod for mod in MODULES if name in vars(mod)]
        assert hits, f"no module of the package has {name!r}"
        for mod in hits:
            monkeypatch.setattr(mod, name, value)

    return patch


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def tone(
    out: Path,
    expr_gate: str,
    dur: float,
    *,
    rate: int = 22050,
    codec: str = "mp3",
    extra: list[str] | None = None,
    freq: int = 440,
) -> Path:
    """A sine tone, on where expr_gate (in t) is 1 and digitally silent elsewhere."""
    src = f"aevalsrc='0.3*sin(2*PI*{freq}*t)*({expr_gate})':s={rate}:d={dur}"
    codec_args = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", "64k"],
        "aac": ["-c:a", "aac", "-b:a", "64k"],
        "flac": ["-c:a", "flac"],
    }[codec]
    ffmpeg("-f", "lavfi", "-i", src, "-ac", "1", *codec_args, *(extra or []), str(out))
    return out


def cover(out: Path, size: int = 300) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"color=c=steelblue:s={size}x{size}", "-frames:v", "1", str(out))
    return out


@pytest.fixture
def make_tone():
    return tone


@pytest.fixture
def make_cover():
    return cover


@pytest.fixture
def run_main(monkeypatch, tmp_path):
    """Call main() with argv, without reading the user's config file."""

    def go(*argv: str) -> int:
        return main([*argv, "--config", str(tmp_path / "none.toml")])

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    return go


def probe(path: Path) -> dict:
    import json

    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


@pytest.fixture
def ffprobe():
    return probe
