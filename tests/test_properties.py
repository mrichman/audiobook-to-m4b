"""Property tests (Hypothesis) for the parsers that read names and text:
folder names, series and part numbers, chapter headings, timestamps and
the changelog. Each states what must hold for every input of a kind, and
Hypothesis looks for one where it doesn't."""

import importlib.util
import itertools
import re
from pathlib import Path
from types import ModuleType

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from audiobook_to_m4b.chapter_list import fmt_stamp, format_chapters, parse_chapters, parse_stamp
from audiobook_to_m4b.constants import PART_RE
from audiobook_to_m4b.gutenberg import parse_text_chapters
from audiobook_to_m4b.metadata import folder_author_title, split_series_title
from audiobook_to_m4b.transcribe import (
    Clip,
    Word,
    parse_spoken_heading,
    roman_to_int,
    spoken_number,
)
from audiobook_to_m4b.util import fmt_time, split_long_chapters

# ---- what names are made of ---------------------------------------------------

LETTERS = st.characters(categories=("Lu", "Ll"))
# A word of letters (any alphabet), capitalized as titles and names are.
word = st.text(LETTERS, min_size=1, max_size=10).map(str.capitalize)
words = st.lists(word, min_size=1, max_size=5).map(" ".join)
# Words that the parsers below treat as keywords; a name made of them is
# ambiguous by design ("Book 2" is a series number).
KEYWORDS = {"book", "bk", "vol", "volume", "no", "part", "pt", "cd", "disc", "disk", "chapter"}
plain_words = st.lists(
    word.filter(lambda w: w.casefold() not in KEYWORDS and not re.fullmatch(r"(?i)[ivxlc]+", w)),
    min_size=1,
    max_size=5,
).map(" ".join)


def roman(n: int) -> str:
    out = ""
    for value, numeral in (
        (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"),
        (1, "i"),
    ):  # fmt: skip
        while n >= value:
            out += numeral
            n -= value
    return out


UNITS = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
TEENS = ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen"]  # fmt: skip
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def spelled(n: int, sep: str = "-") -> str:
    """1..99 in words: 'twenty-one' (or 'twenty one' with sep ' ')."""
    if n < 10:
        return UNITS[n]
    if n < 20:
        return TEENS[n - 10]
    return TENS[n // 10] + (sep + UNITS[n % 10] if n % 10 else "")


# ---- folder names -------------------------------------------------------------


@given(author=words, title=words)
@example(author="Arthur C. Clarke", title="2001 - A Space Odyssey")
def test_folder_name_splits_at_the_first_spaced_dash(author: str, title: str):
    assert folder_author_title(f"{author} - {title}") == (author, title)


@given(st.text(max_size=40))
def test_folder_name_without_a_spaced_dash_names_nobody(name: str):
    assume(not re.search(r"\S\s+-\s+\S", name))
    assert folder_author_title(name) == (None, None)


# ---- series and part numbers --------------------------------------------------

SERIES_FORMS = [
    "{s} [{n:02d}] {t}",
    "{s} #{n}: {t}",
    "{s} Book {n} - {t}",
    "{s}, Book {n} - {t}",
    "{s} {n:02d} - {t}",
    "{s} Vol. {n} - {t}",
]


@given(
    series=plain_words.filter(lambda s: len(re.findall(r"[^\W\d_]", s)) >= 3),
    title=plain_words,
    n=st.integers(1, 99),
    form=st.sampled_from(SERIES_FORMS),
)
def test_a_leading_series_and_number_come_off_the_title(series: str, title: str, n: int, form: str):
    # A bare number is a series number only with a leading zero ("Apollo 13 - ...").
    assume(not (form == "{s} {n:02d} - {t}" and n >= 10))
    got = split_series_title(form.format(s=series, n=n, t=title))
    assert got == (title, series, str(n))


@given(
    series=plain_words.filter(lambda s: len(re.findall(r"[^\W\d_]", s)) >= 3),
    title=plain_words,
    n=st.integers(1, 99),
)
@example(series="Été Saga", title="A", n=1)  # letters of any alphabet make a series name
def test_a_roman_book_number_is_read_as_a_number(series: str, title: str, n: int):
    assume(len(roman(n)) <= 7)  # roman_to_int's limit: LXXVIII (78), not LXXXVIII (88)
    got = split_series_title(f"{series} Book {roman(n).upper()} - {title}")
    assert got == (title, series, str(n))


@given(st.text(max_size=60))
def test_splitting_a_series_never_loses_the_title(text: str):
    title, series, number = split_series_title(text)
    if series is None:
        assert (title, number) == (text, None)
    else:
        assert title and title in text and series in text
        assert number is None or re.fullmatch(r"\d+(?:\.\d+)?", number)


@given(
    base=plain_words,
    n=st.integers(1, 999),
    form=st.sampled_from(
        ["{b} CD{n}", "{b} Disc {n}", "{b} - Part {n}", "{b} [{n:02d}]", "{b} ({n} of 999)"]
    ),
)
def test_a_part_folder_gives_its_book_and_number(base: str, n: int, form: str):
    m = PART_RE.match(form.format(b=base, n=n))
    assert m is not None
    assert m["base"].strip(" _.,-") == base
    assert int(m["n1"] or m["n2"] or m["n3"]) == n


@given(st.text(max_size=40))
def test_a_part_number_is_always_a_number(name: str):
    if m := PART_RE.match(name):
        assert (m["n1"] or m["n2"] or m["n3"]).isdigit()


# ---- chapter headings ---------------------------------------------------------


@given(st.integers(1, 399))
def test_roman_numerals_up_to_seven_letters(n: int):
    r = roman(n)
    assert roman_to_int(r) == (n if len(r) <= 7 else None)


@given(st.integers(1, 99), st.sampled_from(["-", " "]))
def test_spoken_numbers(n: int, sep: str):
    tokens = [*spelled(n, sep).split(), "the", "end"]
    value, used = spoken_number(tokens)
    assert value == n
    assert tokens[used:] == ["the", "end"]


@given(n=st.integers(1, 99), title=plain_words)
@example(n=20, title="One Last Chance")  # once read as chapter 21, "Last Chance"
def test_a_spoken_heading_gives_its_number_and_title(n: int, title: str):
    said = ["Chapter", f"{spelled(n)}.", *title.split()]
    said[-1] += "."
    # Read without a pause: one would end the title.
    clip = Clip([Word(w, i * 0.3, i * 0.3 + 0.3) for i, w in enumerate(said)], [], [])
    heading = parse_spoken_heading(clip)
    assert heading is not None
    assert (heading.label, heading.number) == ("Chapter", n)
    assert heading.title is not None and heading.title.casefold() == title.casefold()


prose = st.lists(
    st.text(st.characters(categories=("Ll",), max_codepoint=0x7F), min_size=1, max_size=8),
    min_size=1,
    max_size=40,
).map(" ".join)


@given(
    chapters=st.lists(st.tuples(plain_words, prose), min_size=1, max_size=12),
    numerals=st.sampled_from(["roman", "arabic"]),
    contents=st.booleans(),
)
def test_gutenberg_headings_give_titles_and_word_counts(
    chapters: list[tuple[str, str]], numerals: str, contents: bool
):
    def num(i: int) -> str:
        return roman(i).upper() if numerals == "roman" else str(i)

    heads = [f"CHAPTER {num(i)}. {t.upper()}" for i, (t, _) in enumerate(chapters, 1)]
    toc = "\n".join(heads) + "\n\n" if contents else ""
    body = "".join(f"\n\n{h}\n\n{text}\n" for h, (_, text) in zip(heads, chapters))
    text = f"*** START OF THE BOOK ***\n{toc}{body}\n*** END OF THE BOOK ***\nlicense words"
    titles, counts = parse_text_chapters(text)
    assert titles == [t.upper() for t, _ in chapters]
    assert counts == [len(p.split()) for _, p in chapters]


# ---- timestamps ---------------------------------------------------------------


@given(st.floats(0, 360_000, allow_nan=False))
def test_fmt_time_reads_back_to_the_second(sec: float):
    h, m, s = map(int, fmt_time(sec).split(":"))
    assert 0 <= m < 60 and 0 <= s < 60
    assert h * 3600 + m * 60 + s == int(sec)


@given(st.integers(0, 360_000_000))
def test_a_chapter_stamp_reads_back_to_the_millisecond(ms: int):
    assert round(parse_stamp(fmt_stamp(ms / 1000)) * 1000) == ms


@given(
    starts=st.lists(st.integers(1, 36_000_000), max_size=30, unique=True),
    titles=st.lists(st.text(min_size=1, max_size=30), min_size=31, max_size=31),
)
def test_a_chapter_list_reads_back(starts: list[int], titles: list[str]):
    """Written out and read back, chapters come back the same (to the
    millisecond, a title's runs of white space as one space)."""
    ms = [0, *sorted(starts)]
    duration = (ms[-1] + 5000) / 1000
    names = [" ".join(t.split()) or "-" for t in titles[: len(ms)]]
    assume(not any(n.startswith("#") for n in names))
    chapters = [(a / 1000, b / 1000, n) for a, b, n in zip(ms, [*ms[1:], ms[-1] + 5000], names)]
    back = parse_chapters(format_chapters(chapters, "x.m4b"), duration)
    assert [(round(s * 1000), t) for s, _, t in back] == list(zip(ms, names))
    assert back[-1][1] == duration


@given(
    spans=st.lists(st.floats(1, 200_000, allow_nan=False), min_size=1, max_size=5),
    rate=st.sampled_from([8000, 22050, 44100, 48000, 96000]),
)
def test_long_chapters_are_cut_into_numbered_parts(spans: list[float], rate: int):
    """The parts of each chapter cover it end to end, none too long for the
    chapter track, numbered 1 of n to n of n."""
    chapters: list[tuple[float, float, str]] = []
    t = 0.0
    for i, span in enumerate(spans):
        chapters.append((t, t + span, f"C{i}"))
        t += span
    out = split_long_chapters(chapters, rate)
    limit = min(12 * 3600, 0.9 * (2**31 - 1) / rate)
    assert out[0][0] == 0 and out[-1][1] == t
    for (_, end, _), (start, _, _) in itertools.pairwise(out):
        assert start == pytest.approx(end)
    for i, (start, end, _) in enumerate(chapters):
        parts = [c for c in out if c[2] == f"C{i}" or c[2].startswith(f"C{i} (part ")]
        assert parts[0][0] == start and parts[-1][1] == end
        assert all(b - a <= limit * 1.000001 for a, b, _ in parts)
        if len(parts) > 1:
            assert [p[2] for p in parts] == [
                f"C{i} (part {k} of {len(parts)})" for k in range(1, len(parts) + 1)
            ]


# ---- the changelog ------------------------------------------------------------


def load_changelog() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "changelog.py"
    spec = importlib.util.spec_from_file_location("changelog", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHANGELOG = load_changelog()
version = st.tuples(st.integers(0, 9), st.integers(0, 20), st.integers(0, 20)).map(
    lambda v: ".".join(map(str, v))
)
bullets = st.lists(plain_words.map(lambda w: f"- {w}"), min_size=1, max_size=4).map("\n".join)


@given(
    unreleased=bullets,
    released=st.lists(st.tuples(version, bullets), max_size=4, unique_by=lambda r: r[0]),
    new=version,
)
def test_releasing_dates_the_notes_and_notes_read_them_back(
    tmp_path_factory: pytest.TempPathFactory,
    unreleased: str,
    released: list[tuple[str, str]],
    new: str,
):
    assume(new not in {v for v, _ in released})
    text = "# Changelog\n\nIntro.\n\n## Unreleased\n\n" + unreleased + "\n"
    text += "".join(f"\n## {v} - 2026-01-01\n\n{notes}\n" for v, notes in released)
    path = tmp_path_factory.mktemp("changelog") / "CHANGELOG.md"
    path.write_text(text)
    vars(CHANGELOG)["CHANGELOG"] = path  # the file its functions read
    names = [n for n, _, _ in CHANGELOG.sections(text)]
    assert names == ["Unreleased", *(v for v, _ in released)]
    CHANGELOG.release(new)
    after = path.read_text()
    assert [n for n, _, _ in CHANGELOG.sections(after)] == ["Unreleased", new, *names[1:]]
    body, _, link = CHANGELOG.notes(new).rpartition("\n\n**Full changelog:** ")
    assert body == unreleased
    older = released[0][0] if released else None
    assert link.strip().endswith(f"compare/v{older}...v{new}" if older else f"commits/v{new}")
