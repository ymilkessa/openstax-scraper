"""End-to-end single-page parsing tests against committed fixtures."""

import pytest

from openstax_scraper.adapters import OpenStaxAdapter
from openstax_scraper.adapters.openstax import _math_density
from openstax_scraper.models import PageRecord

A = OpenStaxAdapter()


@pytest.mark.parametrize(
    "text, words, expected",
    [
        # 2 inline + 1 block = 3 segments over 4 words -> 0.75.
        ("$x$ and $y$ and $$z$$", 4, 0.75),
        ("no math here", 2, 0.0),  # no segments
        ("$a$", 1, 1.0),  # one inline span, one word
        ("$$a$$", 1, 1.0),  # one block span, one word
        ("anything", 0, 0.0),  # guard: zero words -> 0.0, no ZeroDivision
    ],
)
def test_math_density_counts_segments_not_dollars(text, words, expected):
    """Each $...$ / $$...$$ counts once (delimiters come in pairs)."""
    assert _math_density(text, words) == expected


@pytest.mark.parametrize(
    "book_url, expected",
    [
        # Any in-book page is normalized to that book's preface.
        ("https://openstax.org/books/us-history/pages/11-1-lewis-and-clark",
         "https://openstax.org/books/us-history/pages/preface"),
        # A stale/invalid slug after /pages/ is discarded, not trusted.
        ("https://openstax.org/books/us-history/pages/this-route-is-bogus",
         "https://openstax.org/books/us-history/pages/preface"),
        # A bare book URL (no /pages/) still resolves to the preface.
        ("https://openstax.org/books/calculus-volume-1",
         "https://openstax.org/books/calculus-volume-1/pages/preface"),
        ("https://openstax.org/books/calculus-volume-1/",
         "https://openstax.org/books/calculus-volume-1/pages/preface"),
    ],
)
def test_seed_url_normalizes_to_preface(book_url, expected):
    assert A.seed_url(book_url) == expected


@pytest.mark.parametrize(
    "bad_url",
    ["https://openstax.org/subjects/math", "https://example.com/", "not-a-url"],
)
def test_seed_url_rejects_non_book_urls(bad_url):
    assert A.seed_url(bad_url) is None


def parse(fixtures, name):
    html, url = fixtures[name]
    return url, A.parse_page(url, html)


def test_section_page_title_and_metadata(fixtures):
    url, page = parse(fixtures, "calc1_1-1-review-of-functions.html")
    assert isinstance(page, PageRecord)
    assert page.title == "1.1 Review of Functions"
    assert page.source.book == "calculus-volume-1"
    assert page.source.book_title == "Calculus Volume 1"
    assert page.source.chapter == "1"
    assert page.source.section == "1.1"
    assert page.content_type == "textbook_section"
    assert page.word_count > 500
    assert page.id  # non-empty stable id
    assert page.content_hash


def test_practice_problems_kept_inline_in_body(fixtures):
    """Problems are not split out — they stay in the page body markdown.

    The review-exercises page is almost entirely practice problems, so its body
    must contain their text (e.g. the problem that begins "A function is always
    one-to-one"), not be stripped down to a near-empty shell. It is also just a
    regular ``textbook_section`` — exercise pages aren't a separate class.
    """
    _, page = parse(fixtures, "calc1_1-review-exercises.html")
    assert page.content_type == "textbook_section"
    assert "A function is always one-to-one" in page.body_text
    assert page.word_count > 200


def test_intro_page_has_images(fixtures):
    _, page = parse(fixtures, "calc1_1-introduction.html")
    assert page.content_type == "chapter_intro"
    assert page.n_images >= 1
    # Images are referenced by absolute URL, not downloaded.
    assert all(u.startswith("http") for u in page.image_urls)


def test_adapter_generalizes_to_other_book(fixtures):
    url, page = parse(fixtures, "algtrig_1-introduction.html")
    assert page.source.book == "algebra-and-trigonometry-2e"
    assert page.source.book_title == "Algebra and Trigonometry 2e"
    assert page.title.startswith("Ch. 1 Introduction")


def test_body_contains_latex_math(fixtures):
    _, page = parse(fixtures, "calc1_1-1-review-of-functions.html")
    assert "$" in page.body_text  # MathML was converted to LaTeX, not dropped


def test_discover_pages_from_preloaded_state(fixtures):
    html, url = fixtures["calc1_1-1-review-of-functions.html"]
    pages = A.discover_pages(url, html)
    assert len(pages) > 50  # full book TOC
    assert all("/books/calculus-volume-1/pages/" in u for u in pages)
    assert any(u.endswith("1-1-review-of-functions") for u in pages)
    assert len(pages) == len(set(pages))  # deduped

    slugs = {u.rsplit("/", 1)[-1] for u in pages}
    # Container (toggle) nodes are NOT fetchable pages and must be excluded:
    # the book root, the title-named chapter containers, the "Chapter Review"
    # groups, and the answer-key group all 404 if fetched.
    assert "calculus-volume-1" not in slugs              # book root
    assert "1-functions-and-graphs" not in slugs         # chapter container
    assert "1-chapter-review" not in slugs               # EOC toggle group
    assert "answer-key" not in slugs                     # answer-key group
    # Leaf pages ARE included, including the per-chapter answer-key leaves
    # (slug "chapter-N", which the old slug-pattern filter wrongly dropped).
    assert "1-key-concepts" in slugs                     # composite leaf page
    assert "chapter-1" in slugs                          # answer-key leaf (HTTP 200)
