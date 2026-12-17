"""What's sent to Audiobookshelf about a book: details from a new file, and
edits made there carried over to a moved book's new entry."""

from typing import Any

from audiobook_to_m4b.audiobookshelf import carried_details, details_update

FILE: dict[str, Any] = {
    "narrators": ["Kate Reading", "Michael Kramer"],
    "publisher": "Macmillan Audio",
    "series": {"name": "The Stormlight Archive", "sequence": "4"},
    "description": "The fourth book.",
    "asin": "B08FHBV4ZX",
}


def test_a_new_entry_gets_what_the_scan_left_out():
    stored: dict[str, Any] = {
        "narrators": ["kate reading", "Michael Kramer"],
        "description": None,
        "series": [],
    }
    assert details_update(stored, FILE) == {
        "publisher": "Macmillan Audio",
        "description": "The fourth book.",
        "series": [{"name": "The Stormlight Archive", "sequence": "4"}],
        "asin": "B08FHBV4ZX",
    }


def test_a_known_entry_keeps_its_description_and_other_series():
    stored: dict[str, Any] = {
        "narrators": ["Someone Else"],
        "publisher": "Macmillan Audio",
        "description": "Edited in Audiobookshelf.",
        "series": [
            {"id": "s1", "name": "Cosmere", "sequence": "12"},
            {"id": "s2", "name": "The Stormlight Archive", "sequence": "3"},
        ],
        "asin": "B08FHBV4ZX",
    }
    assert details_update(stored, FILE) == {
        "narrators": ["Kate Reading", "Michael Kramer"],
        "series": [
            {"name": "Cosmere", "sequence": "12"},
            {"name": "The Stormlight Archive", "sequence": "4"},
        ],
    }
    same: dict[str, Any] = {
        **stored,
        "narrators": FILE["narrators"],
        "series": [stored["series"][0], {"name": "the stormlight archive", "sequence": "4"}],
    }
    assert details_update(same, FILE) == {}
    assert details_update(stored, {}) == {}


def test_a_moved_book_gets_back_what_was_edited():
    old: dict[str, Any] = {
        "metadata": {
            "title": "Saturn Run",
            "authors": [{"id": "a1", "name": "John Sandford"}, {"id": "a2", "name": "Ctein"}],
            "narrators": ["Eric Conger"],
            "series": [],
            "publisher": "Penguin Audio",
            "description": "",
            "explicit": False,
        },
        "tags": ["favorites"],
    }
    new: dict[str, Any] = {
        "metadata": {
            "title": "Saturn Run",
            "authors": [{"id": "a1", "name": "John Sandford"}],
            "narrators": [],
            "explicit": False,
        },
        "tags": [],
    }
    assert carried_details(old, new) == {
        "metadata": {
            "authors": [{"name": "John Sandford"}, {"name": "Ctein"}],
            "narrators": ["Eric Conger"],
            "publisher": "Penguin Audio",
        },
        "tags": ["favorites"],
    }
    assert carried_details(old, old) == {}
    assert carried_details({}, new) == {}
