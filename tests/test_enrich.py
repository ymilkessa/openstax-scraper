"""Enrichment: language, reading time, and offline keyword extraction."""

from openstax_scraper.adapters import OpenStaxAdapter
from openstax_scraper.enrich import (
    _plain_text,
    detect_language,
    enrich_page,
    extract_keywords,
    reading_time_min,
)

A = OpenStaxAdapter()


def test_reading_time_is_words_over_200():
    assert reading_time_min(0) == 0.0
    assert reading_time_min(200) == 1.0
    assert reading_time_min(1342) == 6.7  # 1342 / 200 = 6.71 -> 6.7


def test_plain_text_strips_math_and_markdown():
    plain = _plain_text("# Heading\n\nLet $f(x)=3x^2$ be a **function** with $$x>0$$.")
    assert "$" not in plain
    assert "#" not in plain and "*" not in plain
    assert "function" in plain
    assert "Heading" in plain


def test_detect_language_english_and_short_guard():
    assert detect_language("short") is None  # below the min-length guard
    english = "The derivative of a function measures its instantaneous rate of change."
    assert detect_language(english) == "en"


def test_extract_keywords_offline_and_deduped():
    text = (
        "A function relates inputs to outputs. The domain of a function is the set "
        "of inputs; the range is the set of outputs. Functions can be graphed."
    )
    kws = extract_keywords(text, max_n=5)
    assert kws  # non-empty
    assert len(kws) <= 5
    assert all(k == k.lower() for k in kws)        # lower-cased
    assert len(kws) == len(set(kws))               # de-duplicated
    assert any("function" in k for k in kws)       # picks the dominant topic


def test_enrich_page_fills_blank_fields(fixtures):
    html, url = fixtures["calc1_1-1-review-of-functions.html"]
    page = A.parse_page(url, html)
    assert page.language is None and page.reading_time_min is None  # parser leaves blank
    enrich_page(page, keywords_mode="heuristic")
    assert page.language == "en"
    assert page.reading_time_min and page.reading_time_min > 0
    assert page.keywords  # populated

    # "none" mode must leave keywords empty but still set the cheap signals.
    page.keywords = ["stale"]
    enrich_page(page, keywords_mode="none")
    assert page.keywords == []
