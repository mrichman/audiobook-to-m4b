"""Transcription with Whisper (mlx-whisper or OpenAI's): opening credits and
chapter headings read aloud."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, override
lazy import itertools
lazy import statistics
lazy import tempfile

from .discovery import timeline_position
from .media import find_whisper, is_mlx_whisper, script_python
from .output import note, say
from .util import die, pmap, run

if TYPE_CHECKING:
    from .discovery import Track
    from .options import Options


INSTALL_WHISPER = (
    "on Apple Silicon `uv tool install mlx-whisper`; elsewhere `brew install openai-whisper` "
    "or `uv tool install openai-whisper`"
)


@dataclass
class Word:
    text: str
    start: float
    end: float


@dataclass
class Clip:
    words: list[Word]
    segments: list[str]
    pauses: list[tuple[float, float]]


def whisper_exe(args: Options) -> str | None:
    return find_whisper(args.whisper)


def whisper_model(args: Options, exe: str) -> str:
    """The model asked for, else the default for this Whisper: mlx-whisper
    runs small.en, which mishears less than base.en, in less time than
    OpenAI's whisper takes over base.en on the CPU."""
    return args.whisper_model or ("small.en" if is_mlx_whisper(exe) else "base.en")


def mlx_repo(model: str) -> str:
    """mlx-whisper's model for a name such as small.en: mlx-community's
    conversion. A Hugging Face repo ("org/name") or a folder is used as is."""
    if "/" in model or Path(model).expanduser().exists():
        return model
    return f"mlx-community/whisper-{model}-mlx"


def model_cached(model: str, *, mlx: bool) -> bool:
    """Whether the model is on disk already (else the first run downloads it)."""
    if not mlx:
        return Path(f"~/.cache/whisper/{model}.pt").expanduser().exists()
    repo = mlx_repo(model)
    if Path(repo).expanduser().exists():
        return True  # a folder: nothing to download
    hub = os.environ.get("HF_HUB_CACHE") or str(
        Path(os.environ.get("HF_HOME") or "~/.cache/huggingface") / "hub"
    )
    return (Path(hub).expanduser() / ("models--" + repo.replace("/", "--"))).is_dir()


def openai_whisper_cmd(exe: str, wavs: list[Path], model: str, outdir: Path) -> list[str]:
    """OpenAI's whisper over wavs, writing outdir/<stem>.json for each."""
    cmd = [exe, *map(str, wavs), "--model", model, "--output_format", "json"]
    cmd += ["--output_dir", str(outdir), "--word_timestamps", "True"]
    cmd += ["--fp16", "False", "--verbose", "False"]
    if model.endswith(".en"):
        cmd += ["--language", "en"]
    return cmd


# Run by the Python that mlx_whisper runs with: its command, given several
# files, writes every transcript under the first one's name, and given them
# one at a time loads the model again for each.
MLX_SCRIPT = """
import json, pathlib, sys
import mlx_whisper
repo, language, outdir, *wavs = sys.argv[1:]
for wav in wavs:
    r = mlx_whisper.transcribe(
        wav, path_or_hf_repo=repo, word_timestamps=True, language=language or None
    )
    out = pathlib.Path(outdir, pathlib.Path(wav).stem + ".json")
    out.write_text(json.dumps({"segments": r["segments"]}, default=float), encoding="utf-8")
"""


def mlx_transcribe(
    exe: str, wavs: list[Path], model: str, outdir: Path
) -> subprocess.CompletedProcess[str]:
    """mlx-whisper over wavs, writing outdir/<stem>.json for each."""
    repo = mlx_repo(model)
    language = "en" if model.removesuffix("-mlx").endswith(".en") else ""
    if python := script_python(Path(exe)):
        return run([*python, "-c", MLX_SCRIPT, repo, language, str(outdir), *map(str, wavs)])
    # Its interpreter can't be seen (a wrapper script): the command, a file at a time.
    cmd = [exe, "--model", repo, "--output-format", "json", "--output-dir", str(outdir)]
    cmd += ["--word-timestamps", "True", "--verbose", "False"]
    if language:
        cmd += ["--language", language]
    outs = [run([*cmd, str(w)]) for w in wavs]
    return next((o for o in outs if o.returncode != 0), outs[-1])


def detect_silence(
    path: Path,
    noise_db: float,
    min_len: float,
    length: float | None = None,
    *,
    sseof: float | None = None,
) -> list[tuple[float, float]]:
    """(start, end) of each stretch of silence in a file, in seconds."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if sseof is not None:
        cmd += ["-sseof", f"{-sseof}"]
    cmd += [
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_len}",
        "-f",
        "null",
        "-",
    ]
    out = run(cmd)
    found: list[tuple[float, float]] = []
    start = None
    for m in re.finditer(r"silence_(start|end): (-?[\d.]+)", out.stderr):
        if m.group(1) == "start":
            start = float(m.group(2))
        elif start is not None:
            found.append((start, float(m.group(2))))
            start = None
    if start is not None and length is not None:  # silence ran to the end
        found.append((start, length))
    return found


def extract_clip(
    tracks: list[Track], file_starts: list[float], at: float, length: float, out: Path
) -> Path:
    """Mono 16 kHz WAV of the output timeline from `at`, for transcription."""
    i, off = timeline_position(file_starts, at)
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{off:.3f}",
            "-t",
            f"{length:.3f}",
            "-i",
            str(tracks[i].path),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(out),
        ]
    )
    return out


def transcribe(wavs: list[Path], args: Options, outdir: Path) -> list[Clip]:
    """Word-timed transcripts of short clips, plus the pauses in each clip."""
    exe = whisper_exe(args)
    if not exe:
        die(f"transcription needs Whisper: {INSTALL_WHISPER}")
    model = whisper_model(args, exe)
    mlx = is_mlx_whisper(exe)
    say(
        f"Transcribing {len(wavs)} clip(s) with {'mlx-whisper' if mlx else 'Whisper'} ({model})"
        f"{'' if model_cached(model, mlx=mlx) else ', downloading the model first'} ..."
    )
    if mlx:
        out = mlx_transcribe(exe, wavs, model, outdir)
    else:
        out = run(openai_whisper_cmd(exe, wavs, model, outdir))
    pauses = pmap(lambda w: detect_silence(w, -40, 0.45), wavs)
    clips: list[Clip] = []
    for wav, ps in zip(wavs, pauses):
        f = outdir / f"{wav.stem}.json"
        if not f.exists():
            clips.append(Clip([], [], ps))
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        segs = data.get("segments", [])
        words = [
            Word(w["word"].strip(), float(w["start"]), float(w["end"]))
            for s in segs
            for w in s.get("words", [])
            if w.get("word", "").strip()
        ]
        clips.append(Clip(words, [s.get("text", "").strip() for s in segs], ps))
    if out.returncode != 0 and not any(c.words for c in clips):
        die(f"whisper failed: {out.stderr.strip()[-400:]}")
    return clips


# ---- opening credits ------------------------------------------------------


@dataclass
class Credits:
    narrator: str | None = None
    publisher: str | None = None
    year: str | None = None
    text: str = ""

    @override
    def __str__(self) -> str:
        bits = [
            f"narrated by {self.narrator}" if self.narrator else None,
            self.publisher,
            self.year,
        ]
        return "; ".join(b for b in bits if b) or "nothing identifying"


_CAP = r"(?:[A-Z]\.|[A-Z][\w'’\-]*)"
_NAME = rf"{_CAP}(?:\s+(?:{_CAP}|de|van|von|der|la|le|du)){{0,3}}"
_ORG = rf"{_CAP}(?:\s+(?:{_CAP}|&|and|of)){{0,4}}"


def parse_credits(text: str) -> Credits:
    """Narrator, producer/publisher and year from a transcript of the opening."""
    c = Credits(text=text)
    if m := re.search(rf"\b(?i:narrated|read|performed)\s+(?i:by)\s+({_NAME})", text):
        c.narrator = m.group(1).rstrip(".,")
    for pat in (
        (
            rf"\b(?i:produced|published|recorded|presented|released)\b[^.]{{0,60}}?"
            rf"\b(?i:by)\s+({_ORG})"
        ),
        rf"({_ORG})\s+(?i:presents)\b",
    ):
        if m := re.search(pat, text):
            c.publisher = m.group(1).rstrip(".,")
            break
    if m := re.search(
        r"\b(?i:produced|recorded|published|copyright|©)\b[^.]{0,50}?"
        r"\b((?:19|20)\d{2})\b",
        text,
    ):
        c.year = m.group(1)
    return c


def listen_to_credits(
    tracks: list[Track], file_starts: list[float], args: Options
) -> Credits | None:
    if not whisper_exe(args):
        note(f"install Whisper ({INSTALL_WHISPER}) to match editions by their opening credits")
        return None
    with tempfile.TemporaryDirectory(prefix="m4b-credits-") as tmp:
        wav = extract_clip(tracks, file_starts, 0.0, 60.0, Path(tmp) / "credits.wav")
        clip = transcribe([wav], args, Path(tmp))[0]
    return parse_credits(" ".join(clip.segments))


# ---- chapter headings read aloud ------------------------------------------

_SMALL_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "as",
        "at",
        "but",
        "by",
        "for",
        "from",
        "in",
        "into",
        "nor",
        "of",
        "on",
        "onto",
        "or",
        "the",
        "to",
        "up",
        "via",
        "vs",
        "with",
    ]
)
_NUMBER_WORDS = {
    w: i
    for i, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
        ]
    )
}
_TENS_WORDS = {
    w: 10 * i
    for i, w in enumerate(
        ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
    )
    if w != "_"
}
# The type checker can't call 3.15's frozendict yet (pyright ignore below).
_LABELLED = frozendict({"chapter": "Chapter", "part": "Part", "book": "Book"})  # pyright: ignore[reportCallIssue]
_STANDALONE = frozendict(
    {  # pyright: ignore[reportCallIssue]
        "prologue": "Prologue",
        "epilogue": "Epilogue",
        "introduction": "Introduction",
        "preface": "Preface",
        "foreword": "Foreword",
        "afterword": "Afterword",
        "interlude": "Interlude",
        "appendix": "Appendix",
        "postscript": "Postscript",
        "dedication": "Dedication",
        "coda": "Coda",
        "acknowledgments": "Acknowledgments",
        "acknowledgements": "Acknowledgements",
    }
)


def smart_title(s: str) -> str:
    """Title-case text from a transcript, leaving small words and names alone."""
    words = s.split()
    out: list[str] = []
    for i, w in enumerate(words):
        core = w.lower().strip("\"'“”‘’")
        if 0 < i < len(words) - 1 and core in _SMALL_WORDS:
            out.append(w.lower())
        elif w.isupper() or w.islower():
            out.append(re.sub(r"[A-Za-z]", lambda m: m.group(0).upper(), w.lower(), count=1))
        else:
            out.append(w)  # mixed case already: McDonald, iPhone
    return " ".join(out)


def roman_to_int(s: str) -> int | None:
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
    if not re.fullmatch(r"[ivxlc]{1,7}", s):
        return None
    total = 0
    for a, b in zip(s, s[1:] + " "):
        total += -vals[a] if b != " " and vals[a] < vals[b] else vals[a]
    return total


def spoken_number(tokens: list[str]) -> tuple[int | None, int]:
    """Parse a chapter number from transcript tokens: (value, tokens used)."""
    if not tokens:
        return None, 0
    t0 = tokens[0]
    if t0.isdigit():
        return int(t0), 1
    if (r := roman_to_int(t0)) is not None:
        return r, 1
    parts = t0.split("-")
    if parts[0] in _TENS_WORDS:
        val = _TENS_WORDS[parts[0]]
        if len(parts) > 1 and parts[1] in _NUMBER_WORDS:
            return val + _NUMBER_WORDS[parts[1]], 1
        if len(tokens) > 1 and tokens[1] in _NUMBER_WORDS and _NUMBER_WORDS[tokens[1]] < 10:
            return val + _NUMBER_WORDS[tokens[1]], 2
        return val, 1
    if t0 in _NUMBER_WORDS:
        return _NUMBER_WORDS[t0], 1
    return None, 0


def spoken_title(words: list[Word], pauses: list[tuple[float, float]]) -> str | None:
    """The heading's title: the words up to the narrator's pause after it.

    Whisper's word times smear pauses into neighbouring words, so the pause is
    measured in the audio: the first one that starts after the title's first
    word ends. A run of more than ten words without one is prose, not a title.
    """
    if not words:
        return None
    pause = next((s for s, _ in pauses if s >= words[0].end - 0.05), None)
    taken: list[Word] = []
    for k, w in enumerate(words[:11]):
        if pause is not None and w.end > pause + 0.25:
            break
        taken.append(w)
        if re.search(r"[.!?]$", w.text):
            break
        if k + 1 < len(words) and words[k + 1].start - w.end >= 0.5:
            break
    if not taken or len(taken) > 10:
        return None
    text = " ".join(w.text for w in taken).strip(" .,:;!?-—")
    return smart_title(text) if text else None


@dataclass
class SpokenHeading:
    label: str
    number: int | None
    title: str | None

    def text(self) -> str:
        base = f"{self.label} {self.number}" if self.number is not None else self.label
        return f"{base}: {self.title}" if self.title else base


def number_span(words: list[Word], j: int) -> int:
    """How many words from words[j] on may make a chapter's number: two
    ("Twenty one"), or one when Whisper ended a sentence after the first
    ("Twenty. One Last Chance" is chapter 20, not 21)."""
    return 1 if j < len(words) and re.search(r"[.!?:;,]$", words[j].text) else 2


def parse_spoken_heading(clip: Clip, *, anywhere: bool = False) -> SpokenHeading | None:
    """'Chapter 16. Most Remarkable.' -> Chapter 16: Most Remarkable.

    Normally the heading must open the clip. With anywhere=True (the first
    chapter, which may start with the opening credits) it can come later, but
    only as an explicit "Chapter N" or a section name such as "Prologue".
    """
    words = clip.words
    toks = [re.sub(r"[^\w'-]", "", w.text.lower().replace("’", "'")) for w in words]
    limit = len(toks) if anywhere else min(len(toks), 6)
    for i in range(limit):
        tok = toks[i]
        if tok in _LABELLED and not (anywhere and tok == "book"):
            num, used = spoken_number(toks[i + 1 : i + 1 + number_span(words, i + 1)])
            if num is None:
                continue
            label, j = _LABELLED[tok], i + 1 + used
        elif tok in _STANDALONE:
            label, j, num = _STANDALONE[tok], i + 1, None
        elif tok in ("author's", "authors", "authors'") and toks[i + 1 : i + 2] == ["note"]:
            label, j, num = "Author's Note", i + 2, None
        else:
            continue
        return SpokenHeading(label, num, spoken_title(words[j:], clip.pauses))
    return None


def narration_titles(
    tracks: list[Track], file_starts: list[float], starts: list[float], args: Options
) -> tuple[list[str | None], str]:
    """A title for each chapter from the heading its narrator reads."""
    with tempfile.TemporaryDirectory(prefix="m4b-narration-") as tmp:
        tmpd = Path(tmp)
        wavs = pmap(
            lambda ix: extract_clip(
                tracks,
                file_starts,
                ix[1],
                60.0 if ix[0] == 0 else 15.0,
                tmpd / f"ch{ix[0]:04d}.wav",
            ),
            list(enumerate(starts)),
        )
        clips = transcribe(wavs, args, tmpd)
    heads = [parse_spoken_heading(c, anywhere=(i == 0)) for i, c in enumerate(clips)]
    return number_headings(heads, clips)


def bare_number_heading(clip: Clip, expect: int) -> SpokenHeading | None:
    """'Four. The Apes.': a heading whose "Chapter" Whisper didn't write down."""
    toks = [re.sub(r"[^\w'-]", "", w.text.lower()) for w in clip.words[:4]]
    for i in range(min(2, len(toks))):
        num, used = spoken_number(toks[i : i + number_span(clip.words, i)])
        if num == expect:
            return SpokenHeading("Chapter", num, spoken_title(clip.words[i + used :], clip.pauses))
    return None


def number_headings(
    heads: list[SpokenHeading | None], clips: list[Clip]
) -> tuple[list[str | None], str]:
    """Check heard chapter numbers against the chapters' order and fix slips.

    Whisper mishears numbers ("XXIII" for "XXVIII") and sometimes drops the
    word "Chapter". The usual offset between position and number (1 when
    chapter 1 comes first; less after a prologue) tells which number each
    chapter should have.
    """
    pairs = [
        (i, h.number)
        for i, h in enumerate(heads)
        if h and h.label == "Chapter" and h.number is not None
    ]
    fixed = recovered = 0
    if len(pairs) >= 3:
        offset = statistics.mode(n - i for i, n in pairs)
        agree = sum(n - i == offset for i, n in pairs)
        if agree >= 0.6 * len(pairs):
            for i, h in enumerate(heads):
                expect = i + offset
                if h is None:
                    if expect >= 1 and (h := bare_number_heading(clips[i], expect)):
                        heads[i] = h
                        recovered += 1
                elif h.label == "Chapter" and h.number is not None and h.number != expect:
                    h.number = expect
                    fixed += 1
    found = sum(h is not None for h in heads)
    titled = sum(bool(h and h.title) for h in heads)
    nums = [h.number for h in heads if h and h.label == "Chapter" and h.number is not None]
    out_of_order = sum(b <= a for a, b in itertools.pairwise(nums))
    summary = f"headings heard in {found} of {len(heads)} chapters, {titled} with titles"
    if recovered:
        summary += f" ({recovered} without the word 'Chapter')"
    if fixed:
        summary += f"; {fixed} misheard chapter number(s) corrected from their order"
    if out_of_order:
        summary += f"; chapter numbers out of order {out_of_order} time(s), so check them"
    summary += ". Titles are as heard; Whisper can mishear names and rare words"
    return [h.text() if h else None for h in heads], summary
