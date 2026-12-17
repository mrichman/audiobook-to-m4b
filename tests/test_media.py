"""Reading what FFmpeg measures, from output it printed, and the checks on a
finished book, from files described with fake_media: neither needs FFmpeg."""

from pathlib import Path
from typing import Any

import pytest
from conftest import FakeMedia, PatchAll

from audiobook_to_m4b.chapters import silence_chapter_starts
from audiobook_to_m4b.discovery import load_track
from audiobook_to_m4b.media import parse_loudness, parse_silences
from audiobook_to_m4b.options import parse_args
from audiobook_to_m4b.plan import BookPlan, plan_book
from audiobook_to_m4b.util import BookError
from audiobook_to_m4b.verify import verify_output

# FFmpeg 9.1's stderr for silencedetect=noise=-40dB:d=0.5 over a 6 s tone
# that stops at 2-3.5 s and from 5 s to the end.
SILENCEDETECT = """\
Input #0, flac, from 'sil.flac':
  Duration: 00:00:06.00, start: 0.000000, bitrate: 144 kb/s
  Stream #0:0: Audio: flac, 22050 Hz, mono, s32 (24 bit)
Stream mapping:
  Stream #0:0 -> #0:0 (flac (native) -> pcm_s16le (native))
Output #0, null, to 'pipe:':
  Stream #0:0: Audio: pcm_s16le, 22050 Hz, mono, s16, 352 kb/s
[Parsed_silencedetect_0 @ 0x600003dd8000] silence_start: 2
[Parsed_silencedetect_0 @ 0x600003dd8000] silence_end: 3.500045 | silence_duration: 1.500045
[Parsed_silencedetect_0 @ 0x600003dd8000] silence_start: 5
[Parsed_silencedetect_0 @ 0x600003dd8000] silence_end: 6 | silence_duration: 1
[out#0/null @ 0x600003fdc180] video:0KiB audio:258KiB subtitle:0KiB other streams:0KiB
size=N/A time=00:00:06.00 bitrate=N/A speed=3.2e+03x elapsed=0:00:00.00
"""

# FFmpeg 9.1's stderr for loudnorm=I=-18:TP=-1.5:LRA=11:print_format=json.
LOUDNORM = """\
  Stream #0:0: Audio: pcm_s16le, 192000 Hz, mono, s16, 3072 kb/s
[Parsed_loudnorm_0 @ 0x600002ebc9a0]
{
\t"input_i" : "-14.78",
\t"input_tp" : "-10.46",
\t"input_lra" : "1.20",
\t"input_thresh" : "-25.01",
\t"output_i" : "-17.36",
\t"output_tp" : "-12.51",
\t"output_lra" : "2.50",
\t"output_thresh" : "-27.58",
\t"normalization_type" : "dynamic",
\t"target_offset" : "-0.64"
}
[out#0/null @ 0x600002cb8240] video:0KiB audio:2250KiB subtitle:0KiB other streams:0KiB
size=N/A time=00:00:06.00 bitrate=N/A speed=92.7x elapsed=0:00:00.06
"""


def test_silences_are_read_from_silencedetect():
    assert parse_silences(SILENCEDETECT) == [(2.0, 3.500045), (5.0, 6.0)]


def test_a_silence_without_an_end_runs_to_the_length_given():
    unended = SILENCEDETECT.replace(
        "[Parsed_silencedetect_0 @ 0x600003dd8000] silence_end: 6 | silence_duration: 1\n", ""
    )
    assert parse_silences(unended, 6.25) == [(2.0, 3.500045), (5.0, 6.25)]
    assert parse_silences(unended) == [(2.0, 3.500045)]  # no length: left out


def test_no_silence_found():
    assert parse_silences("size=N/A time=00:00:06.00 bitrate=N/A\n") == []


def test_loudness_is_read_from_loudnorm():
    m = parse_loudness(LOUDNORM)
    assert (m["input_i"], m["input_tp"], m["input_lra"]) == ("-14.78", "-10.46", "1.20")
    assert (m["input_thresh"], m["target_offset"]) == ("-25.01", "-0.64")


def test_loudness_fails_plainly_when_ffmpeg_measured_nothing():
    with pytest.raises(BookError, match="couldn't measure loudness"):
        parse_loudness("list.txt: Invalid data found when processing input\n")


def test_chapters_start_at_long_silences(
    fake_media: FakeMedia, patch_all: PatchAll, tmp_path: Path
):
    found = {
        # A pause; another too soon after it to start a chapter; silence at the end.
        "01.mp3": [(500.0, 503.0), (505.0, 508.0), (1198.0, 1200.0)],
        "02.mp3": [],  # no silence: carries on the chapter the file before started
        "03.mp3": [(0.0, 1.5)],  # silence at the start: a chapter starts with the file
    }

    def detect_silence(path: Path, *_: float | None) -> list[tuple[float, float]]:
        return found[path.name]

    patch_all("detect_silence", detect_silence)
    tracks = [load_track(fake_media(tmp_path / name, duration=1200.0)) for name in found]
    starts = silence_chapter_starts(tracks, [1200.0] * 3, -30, 2.0)
    # Half a second before the speech after the pause; then the file boundaries.
    assert starts == [0.0, 502.5, 1200.0, 2400.0]


# ---- the checks on a finished book ---------------------------------------------


@pytest.fixture
def copied(fake_media: FakeMedia, tmp_path: Path) -> BookPlan:
    """A plan to copy two 10-minute AAC files, a chapter each, into one .m4b."""
    book = tmp_path / "Ann Lee - Spoken"
    for n in (1, 2):
        fake_media(book / f"0{n}.m4a", codec="aac", duration=600.0)
    args = parse_args([str(book), "--config", str(tmp_path / "none.toml"), "-n", "--audio", "copy"])
    plan = plan_book(book, args)
    assert (plan.audio.mode, len(plan.chapters), plan.total) == ("copy", 2, 1200.0)
    return plan


def same_audio(patch_all: PatchAll, same: bool) -> None:
    """The source's and the new file's audio hash alike, or not."""
    patch_all("audio_md5", lambda inputs, _codec: "abc" if same or "concat" in inputs else "def")


def check(
    fake_media: FakeMedia,
    plan: BookPlan,
    *,
    codec: str = "aac",
    duration: float | None = None,
    chapters: list[tuple[float, float, str]] | None = None,
    chapter_track: bool = True,
) -> tuple[list[str], list[str], str | None]:
    """verify_output on a new file as the plan asks for it, but for what's given."""
    new = fake_media(
        plan.output.with_name(".partial.m4b"),
        codec=codec,
        duration=plan.total if duration is None else duration,
        chapters=plan.chapters if chapters is None else chapters,
        chapter_track=chapter_track,
    )
    return verify_output(new, plan, plan.output.with_name("list.txt"), False, False)


def test_a_good_copy_passes_and_is_lossless(
    fake_media: FakeMedia, patch_all: PatchAll, copied: BookPlan
):
    same_audio(patch_all, same=True)
    assert check(fake_media, copied) == ([], [], "audio packets identical to the source")


@pytest.mark.parametrize(
    ("output", "problem"),
    [
        ({"codec": "alac"}, "audio is alac, expected aac"),
        ({"chapters": [(0.0, 1200.0, "Spoken")]}, "1 chapters, expected 2"),
        ({"chapter_track": False}, "the QuickTime chapter track is missing"),
        ({"duration": 1190.0}, "length is 0:19:50, expected 0:20:00"),
    ],
)
def test_a_bad_copy_fails_its_checks(
    fake_media: FakeMedia,
    patch_all: PatchAll,
    copied: BookPlan,
    output: dict[str, Any],
    problem: str,
):
    same_audio(patch_all, same=True)
    errors, _, _ = check(fake_media, copied, **output)
    assert len(errors) == 1 and errors[0].startswith(problem)


def test_a_length_within_two_seconds_passes(
    fake_media: FakeMedia, patch_all: PatchAll, copied: BookPlan
):
    same_audio(patch_all, same=True)
    assert check(fake_media, copied, duration=1201.5)[0] == []


def test_copied_audio_that_differs_from_the_source_fails(
    fake_media: FakeMedia, patch_all: PatchAll, copied: BookPlan
):
    same_audio(patch_all, same=False)
    errors, _, lossless = check(fake_media, copied)
    assert errors == ["copied audio differs from the source"] and lossless is None


def test_audio_apple_cant_play_is_a_warning(
    fake_media: FakeMedia, patch_all: PatchAll, copied: BookPlan
):
    same_audio(patch_all, same=True)
    copied.tracks[0].codec = "opus"  # copying Opus
    errors, warnings, _ = check(fake_media, copied, codec="opus")
    assert errors == []
    assert warnings == [
        "opus audio in an .m4b won't play in Apple Books or iOS players such as Absorb"
    ]


def test_a_file_without_audio_fails_at_once(copied: BookPlan, tmp_path: Path):
    broken = tmp_path / "broken.m4b"
    broken.touch()  # not described to fake_media: "ffprobe" can't read it
    assert verify_output(broken, copied, tmp_path / "list.txt", False, False) == (
        ["no audio stream in the output"],
        [],
        None,
    )
