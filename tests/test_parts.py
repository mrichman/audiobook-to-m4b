"""A long book encoded in pieces on several cores, then joined (parts.py).

PART_MIN_SECONDS is lowered so a 75-second book splits like a 75-minute one.
Each split encode is compared with a one-piece encode of the same book.
"""

import array
import itertools
import math
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import PatchAll, RunMain, make_options

from audiobook_to_m4b import routing
from audiobook_to_m4b.options import Options
from audiobook_to_m4b.parts import aac_delay, adts_frames, encode_parts
from audiobook_to_m4b.plan import BookPlan
from audiobook_to_m4b.util import BookError

RATE = 22050
# One continuous rising chirp, cut into FLAC files at 20 s and 53 s. The
# encode is cut at 25 s and 50 s, so pieces span files. Audio shifted by even
# one AAC frame no longer matches: the difference is then as loud as the signal.
BOUNDS = (0, 20, 53, 75)
CHIRP = "0.3*sin(2*PI*(300+40*t)*t)+0.1*sin(2*PI*1500*t)"
AAC = ("--audio", "aac", "--encoder", "aac", "-b", "64k")


@pytest.fixture
def chirp_book(tmp_path: Path) -> Path:
    d = tmp_path / "Jane Author - Long Book"
    d.mkdir()
    for i, (a, e) in enumerate(itertools.pairwise(BOUNDS), 1):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
             "-i", f"aevalsrc='{CHIRP}':s={RATE}:d={BOUNDS[-1]}",
             "-af", f"atrim=start_sample={a * RATE}:end_sample={e * RATE}",
             "-c:a", "flac", str(d / f"{i:02}.flac")],
            check=True,
        )  # fmt: skip
    return d


@pytest.fixture
def short_parts(patch_all: PatchAll) -> None:
    patch_all("PART_MIN_SECONDS", 10)


def samples(path: Path) -> array.array[float]:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    return array.array("f", out)


def window_errors(a: array.array[float], b: array.array[float], size: int = 2048) -> list[float]:
    """RMS of a - b in each window of size samples (over the shorter length)."""
    n = min(len(a), len(b))
    return [
        math.sqrt(sum((x - y) ** 2 for x, y in zip(a[i : i + size], b[i : i + size])) / size)
        for i in range(0, n - size + 1, size)
    ]


def build(
    run_main: RunMain, capsys: pytest.CaptureFixture[str], book: Path, out: Path, *opts: str
) -> str:
    """Build book to out; returns what it printed to stderr."""
    assert run_main(str(book), "-o", str(out), *opts) == 0
    return capsys.readouterr().err


@pytest.fixture
def aac_pair(
    chirp_book: Path,
    tmp_path: Path,
    run_main: RunMain,
    capsys: pytest.CaptureFixture[str],
    short_parts: None,
) -> tuple[array.array[float], array.array[float]]:
    """The chirp book encoded to AAC in one piece and in three."""
    whole, parts = tmp_path / "whole.m4b", tmp_path / "parts.m4b"
    err = build(run_main, capsys, chirp_book, whole, *AAC, "--cores", "1")
    assert "parts at once" not in err
    err = build(run_main, capsys, chirp_book, parts, *AAC, "--cores", "3")
    assert "Encoding in 3 parts at once" in err
    assert "didn't work out" not in err  # not the one-piece fallback
    return samples(whole), samples(parts)


@pytest.mark.ffmpeg
def test_aac_parts_join_without_a_gap_or_a_click(
    aac_pair: tuple[array.array[float], array.array[float]],
):
    whole, parts = aac_pair
    errors = window_errors(whole, parts)
    # A gap, a click or a piece off by a frame differs by about the signal's
    # own level (0.2 RMS). The joins measure about 0.002, the encoder's noise.
    assert max(errors) < 0.01
    assert max(abs(x - y) for x, y in zip(whole, parts)) < 0.05
    # Pieces on the same frame grid as the one-piece encode come out
    # bit-identical to it once the encoder has settled.
    assert sum(e == 0 for e in errors) >= len(errors) / 2


@pytest.mark.ffmpeg
def test_aac_parts_keep_the_exact_length(aac_pair: tuple[array.array[float], array.array[float]]):
    # The last frame's padding (here 10 samples; up to 1023) is not audio.
    whole, parts = aac_pair
    assert len(parts) == len(whole) == BOUNDS[-1] * RATE


@pytest.mark.ffmpeg
def test_alac_parts_are_identical_to_one_piece(
    chirp_book: Path,
    tmp_path: Path,
    run_main: RunMain,
    capsys: pytest.CaptureFixture[str],
    short_parts: None,
):
    whole, parts = tmp_path / "whole.m4b", tmp_path / "parts.m4b"
    build(run_main, capsys, chirp_book, whole, "--audio", "alac", "--cores", "1")
    err = build(run_main, capsys, chirp_book, parts, "--audio", "alac", "--cores", "3")
    assert "Encoding in 3 parts at once" in err
    assert "didn't work out" not in err  # not the one-piece fallback
    assert samples(parts) == samples(whole)


def plan(mode: str = "aac", minutes: float = 120, rates: tuple[int, ...] = (44100,)) -> BookPlan:
    """Only what encode_parts reads of a plan."""
    fake: Any = SimpleNamespace(
        audio=SimpleNamespace(mode=mode, sample_rate=44100),
        tracks=[SimpleNamespace(sample_rate=r) for r in rates],
        total=minutes * 60,
    )
    return fake


def opts(cores: int | None = 8, normalize: float | None = None) -> Options:
    return make_options(cores=cores, normalize=normalize)


DECODED = [(Path("x.flac"), 1)]


@pytest.mark.parametrize(
    ("book", "args", "pieces"),
    [
        (plan(), opts(), 4),  # 120 min: one piece per 30 min
        (plan(minutes=600), opts(), 8),  # limited by the cores
        (plan(minutes=29), opts(), 1),  # under 30 min: whole
        (plan(), opts(cores=1), 1),
        (plan(mode="alac"), opts(), 4),
        (plan(mode="copy"), opts(), 1),  # nothing to encode
        (plan(), opts(normalize=-18), 1),  # loudnorm needs the whole book
        (plan(rates=(44100, 22050)), opts(), 1),  # a resampler would move the grid
        (plan(minutes=6000), opts(cores=64), 16),  # never more than 16
    ],
)
def test_encode_parts_count(book: BookPlan, args: Options, pieces: int):
    assert encode_parts(book, args, DECODED) == pieces


def test_encode_parts_leaves_cores_to_other_builds(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(routing, "builds_at_once", 4)
    assert encode_parts(plan(), opts(cores=8), DECODED) == 2
    assert encode_parts(plan(), opts(cores=8), []) == 1  # nothing decoded


@pytest.mark.ffmpeg
def test_aac_delay_is_read_from_the_edit_list(tmp_path: Path):
    assert aac_delay(["-c:a", "aac", "-b:a", "64k"], tmp_path) == 1024


@pytest.mark.ffmpeg
def test_adts_frames(tmp_path: Path):
    raw = tmp_path / "a.aac"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono",
         "-t", "1", "-c:a", "aac", "-f", "adts", str(raw)],
        check=True,
    )  # fmt: skip
    assert adts_frames(raw) == math.ceil((22050 + 1024) / 1024)
    raw.write_bytes(b"not adts at all")
    with pytest.raises(BookError):
        adts_frames(raw)
