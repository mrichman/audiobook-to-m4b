"""Names in either Unicode form.

macOS can hand over decomposed (NFD) names where a Linux NAS stores composed
(NFC) ones, so "Été" can be two different strings for one folder, and a tag
can be in one form while the folder is in the other. Whatever matches names
must give the same answer for both.
"""

import tempfile
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeMedia
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from audiobook_to_m4b.audiobookshelf import path_key
from audiobook_to_m4b.library.audit import audit_library
from audiobook_to_m4b.library.duplicates import find_duplicates, title_key
from audiobook_to_m4b.library.splits import find_splits
from audiobook_to_m4b.util import norm

type Form = Callable[[str], str]


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def nfd(s: str) -> str:
    return unicodedata.normalize("NFD", s)


forms = st.sampled_from([nfc, nfd])
# Titles in Latin letters with accents, which the two forms spell differently.
accented = st.text(alphabet="abcdeéèêëiíïnñoóöuúüçåøß", min_size=4, max_size=12)
titles = st.lists(accented, min_size=1, max_size=3).map(lambda ws: " ".join(ws).capitalize())


@given(st.text())
def test_norm_is_the_same_for_either_form(s: str):
    assert norm(nfc(s)) == norm(nfd(s))


@given(st.text(), st.text())
def test_title_keys_are_the_same_for_either_form(title: str, author: str):
    assert title_key(nfc(title), nfc(author)) == title_key(nfd(title), nfd(author))


@given(st.text())
def test_audiobookshelf_paths_compare_the_same_in_either_form(path: str):
    assert path_key(nfc(path)) == path_key(nfd(path))


def test_accents_dont_hide_a_word():
    """Composed, an accented letter isn't a-z; it must count as its letter,
    not vanish ("Brontë" was "bront", and "Été" nothing at all). Letters
    without a decomposition, and other alphabets, count as they are."""
    assert norm("Brontë") == norm("Bronte") == "bronte"
    assert norm(nfc("Été")) == "ete"
    assert title_key(nfc("Été à Paris")) == "ete a paris"
    assert norm("Jo Nesbø") == "jo nesbø"
    assert norm("Лев Толстой (Unabridged)") == "лев толстои"  # й is и and a breve


# Each example builds a library of described files in a folder of its own:
# the tmp_path a test gets is shared by all of its examples.
LIBRARY = settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])


@LIBRARY
@given(title=titles, author_form=forms, a=forms, a_tag=forms, b=forms, b_tag=forms)
def test_copies_of_a_book_are_duplicates_in_either_form(
    fake_media: FakeMedia, title: str, author_form: Form, a: Form, a_tag: Form, b: Form, b_tag: Form
):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "Audiobooks"
        author = root / author_form("Émile Brontë")
        for n in (1, 2):
            fake_media(author / a(title) / f"0{n}.mp3", duration=1800.0,
                       tags={"album": a_tag(title), "track": str(n)})  # fmt: skip
        tags = {"album": b_tag(title), "title": b_tag(title)}
        fake_media(author / b(f"{title} (Unabridged)") / "book.m4b", codec="aac",
                   duration=3600.0, tags=tags)  # fmt: skip
        groups = find_duplicates(audit_library(root), root)
        assert [sorted(nfc(c.label) for c in g) for g in groups] == [
            sorted(nfc(f"Émile Brontë/{x}") for x in (title, f"{title} (Unabridged)"))
        ]


@LIBRARY
@given(title=titles, author_form=forms, one=forms, two=forms)
def test_parts_of_a_split_book_are_found_in_either_form(
    fake_media: FakeMedia, title: str, author_form: Form, one: Form, two: Form
):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "Audiobooks"
        author = root / author_form("Émile Brontë")
        for n, form in ((1, one), (2, two)):
            fake_media(author / form(f"{title} CD{n}") / "01.mp3", duration=1800.0)
        splits = find_splits(audit_library(root), root)
        assert len(splits) == 1
        assert [nfc(b.folder.name) for _, b in splits[0].parts] == [
            nfc(f"{title} CD1"),
            nfc(f"{title} CD2"),
        ]


def forms_are_two_names(folder: Path) -> bool:
    """Whether this file system keeps two folders whose names differ only in
    Unicode form (Linux does; macOS's file systems take them for one)."""
    (folder / nfc("é")).mkdir()
    return not (folder / nfd("é")).exists()


def test_author_folders_differing_only_in_form_are_one_author(
    fake_media: FakeMedia, tmp_path: Path
):
    if not forms_are_two_names(tmp_path):
        pytest.skip("this file system takes both forms of a name for one")
    root = tmp_path / "Audiobooks"
    # Copied from a Mac, then from Linux: the author folder in each form.
    book = root / nfd("Émile Brontë") / "Été à Paris" / "Été à Paris.m4b"
    fake_media(book, codec="aac", duration=3600.0)
    # Of different lengths, so only being by one author can make them one book.
    fake_media(root / nfc("Émile Brontë") / "Été à Paris (Unabridged)" / "01.mp3", duration=3000.0)
    groups = find_duplicates(audit_library(root), root)
    assert [len(g) for g in groups] == [2]
