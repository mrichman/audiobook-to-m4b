"""Which Whisper runs, with which model, and how mlx-whisper is driven."""

import json
import shutil
import sys
from pathlib import Path

import pytest
from conftest import make_options

from audiobook_to_m4b import options
from audiobook_to_m4b.media import find_whisper
from audiobook_to_m4b.transcribe import (
    mlx_repo,
    mlx_transcribe,
    model_cached,
    openai_whisper_cmd,
    whisper_model,
)

# Stands in for the mlx_whisper package: a transcript that names the clip.
FAKE_MLX = """
import pathlib

def transcribe(audio, *, path_or_hf_repo, word_timestamps, language):
    assert word_timestamps
    word = {"word": " " + pathlib.Path(audio).stem, "start": 0.5, "end": 1.0}
    return {"segments": [{"text": f"{path_or_hf_repo} {language}", "words": [word]}]}
"""


def test_mlx_whisper_comes_first_on_path(monkeypatch: pytest.MonkeyPatch):
    on_path = {"whisper": "/bin/whisper"}
    monkeypatch.setattr(shutil, "which", on_path.get)
    assert find_whisper() == "/bin/whisper"
    on_path["mlx_whisper"] = "/bin/mlx_whisper"
    assert find_whisper() == "/bin/mlx_whisper"
    on_path["/opt/whisper"] = "/opt/whisper"
    assert find_whisper("/opt/whisper") == "/opt/whisper"  # --whisper
    assert find_whisper("nowhere") is None


def test_the_model_suits_the_whisper():
    args = make_options()
    assert whisper_model(args, "/bin/mlx_whisper") == "small.en"
    assert whisper_model(args, "/bin/whisper") == "base.en"
    assert whisper_model(make_options(whisper_model="tiny"), "/bin/mlx_whisper") == "tiny"
    assert mlx_repo("small.en") == "mlx-community/whisper-small.en-mlx"
    assert (
        mlx_repo("mlx-community/whisper-large-v3-turbo") == "mlx-community/whisper-large-v3-turbo"
    )


def test_model_cached_looks_where_each_whisper_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    assert not model_cached("small.en", mlx=True)
    (tmp_path / "hf" / "hub" / "models--mlx-community--whisper-small.en-mlx").mkdir(parents=True)
    assert model_cached("small.en", mlx=True)
    assert model_cached(str(tmp_path), mlx=True)  # a folder holding the model
    monkeypatch.setenv("HOME", str(tmp_path))
    assert not model_cached("base.en", mlx=False)


def test_openai_whisper_command():
    cmd = openai_whisper_cmd("/bin/whisper", [Path("a.wav")], "base.en", Path("/out"))
    assert cmd[:2] == ["/bin/whisper", "a.wav"]
    assert cmd[-2:] == ["--language", "en"]
    assert "--word_timestamps" in cmd


def test_mlx_whisper_runs_once_for_all_clips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """With the command's interpreter in view, every clip is transcribed in one
    process (the model loaded once), each to a JSON file of its own."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "mlx_whisper.py").write_text(FAKE_MLX)
    monkeypatch.setenv("PYTHONPATH", str(lib))
    exe = tmp_path / "mlx_whisper"
    exe.write_text(f"#!{sys.executable}\nraise SystemExit('the command itself ran')\n")
    wavs = [tmp_path / "ch0001.wav", tmp_path / "ch0002.wav"]
    out = mlx_transcribe(str(exe), wavs, "small.en", tmp_path)
    assert out.returncode == 0, out.stderr
    for w in wavs:
        seg = json.loads((tmp_path / f"{w.stem}.json").read_text())["segments"][0]
        assert seg["text"] == "mlx-community/whisper-small.en-mlx en"
        assert seg["words"][0]["word"] == f" {w.stem}"


def test_mlx_whisper_through_a_wrapper_runs_a_clip_at_a_time(tmp_path: Path):
    """A wrapper script hides the interpreter: the command is run for each clip
    (given together, it would name every transcript after the first)."""
    log = tmp_path / "calls"
    exe = tmp_path / "mlx-wrapper"
    exe.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    exe.chmod(0o755)
    wavs = [tmp_path / "a.wav", tmp_path / "b.wav"]
    assert mlx_transcribe(str(exe), wavs, "base", tmp_path).returncode == 0
    calls = log.read_text().splitlines()
    assert len(calls) == 2 and calls[0].endswith("a.wav") and calls[1].endswith("b.wav")
    assert "--language" not in calls[0]  # base isn't English-only


def test_version_names_mlx_whisper(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(shutil, "which", {"mlx_whisper": "/bin/mlx_whisper"}.get)
    monkeypatch.setattr(options, "whisper_version", lambda exe: "0.4.3")
    assert options.version_report().endswith("mlx-whisper 0.4.3 (/bin/mlx_whisper)")
