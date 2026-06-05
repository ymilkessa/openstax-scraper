"""Tests for page classification + routing."""

import pytest

from openstax_scraper.adapters import OpenStaxAdapter

A = OpenStaxAdapter()
BASE = "https://openstax.org/books/calculus-volume-1/pages/"

CASES = [
    ("1-1-review-of-functions", "textbook_section", True),
    ("1-introduction", "chapter_intro", True),
    # Exercise/problem pages are ordinary content sections, not a special class.
    ("1-review-exercises", "textbook_section", True),
    ("1-chapter-review", "textbook_section", True),
    ("2-homework", "textbook_section", True),
    ("3-review-questions", "textbook_section", True),
    ("1-key-terms", "glossary", True),
    ("1-key-equations", "reference", True),
    ("1-key-concepts", "chapter_summary", True),
    ("preface", "front_back_matter", False),
    ("index", "front_back_matter", False),
]


@pytest.mark.parametrize("slug, ctype, keep", CASES)
def test_classify(slug, ctype, keep):
    cls = A.classify(BASE + slug, "")
    assert cls.content_type == ctype
    assert cls.keep_page == keep


def test_parse_url():
    book, slug = A.parse_url(BASE + "1-1-review-of-functions")
    assert book == "calculus-volume-1"
    assert slug == "1-1-review-of-functions"


def test_is_internal():
    assert A.is_internal(BASE + "1-2-basic-classes", book="calculus-volume-1")
    assert not A.is_internal(BASE + "1-2-basic-classes", book="other-book")
    assert not A.is_internal("https://example.com/x")
    assert not A.is_internal("https://openstax.org/subjects")  # not a /books/ page
