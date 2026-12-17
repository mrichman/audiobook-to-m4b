"""Book folders inside other book folders, as Audiobookshelf would misread them."""

import time
from pathlib import Path

from conftest import FakeMedia
from hypothesis import given
from hypothesis import strategies as st

from audiobook_to_m4b.library.audit import audit_library, folders_below

# Folder trees of a few short names, so that folders often sit inside others.
paths = st.lists(st.sampled_from("abc"), min_size=1, max_size=4).map(
    lambda parts: Path("/lib", *parts)
)


@given(st.sets(paths, max_size=30))
def test_folders_below_are_every_pair_one_inside_the_other(folders: set[Path]):
    below = folders_below(folders)
    for up in folders:
        assert sorted(below.get(up, [])) == sorted(f for f in folders if up in f.parents)


def test_a_book_folder_inside_another_is_reported(fake_media: FakeMedia, tmp_path: Path):
    outer = tmp_path / "Author" / "Book"
    fake_media(outer / "01.mp3")
    fake_media(outer / "Extras" / "01.mp3")
    fake_media(outer / "Extras" / "More" / "01.mp3")
    fake_media(tmp_path / "Author" / "Other Book" / "01.mp3")
    problems = {b.folder: b.problems for b in audit_library(tmp_path)}
    assert ("nested", "2 below: Extras, Extras/More") in problems[outer]
    assert ("nested", "1 below: More") in problems[outer / "Extras"]
    assert not any(c == "nested" for c, _ in problems[tmp_path / "Author" / "Other Book"])


def test_a_large_library_is_not_compared_pair_by_pair():
    """5,000 book folders: pair by pair that was 25 million comparisons, over a
    minute here and far longer on a NAS."""
    folders = {Path("/lib", f"Author {n % 900}", f"Book {n}") for n in range(5000)}
    folders |= {f / "Extras" for f in list(folders)[:100]}
    started = time.perf_counter()
    below = folders_below(folders)
    assert time.perf_counter() - started < 1
    assert sum(map(len, below.values())) == 100
