"""Unit tests for the math-aware HTML -> Markdown conversion."""

from __future__ import annotations

from lxml import html as LH

from openstax_scraper.htmlmd import extract_image_urls, to_markdown

BASE = "https://openstax.org/books/chemistry-2e/pages/chapter-1"


def test_to_markdown_survives_comment_nodes():
    """Comment / PI nodes have a non-string tag; conversion must not crash.

    Regression for the live --get-qa failure where a solutions block contained
    an HTML comment and ``etree.QName(<cyfunction Comment>)`` raised ValueError.
    """
    html = (
        "<div><!-- editorial note --><p>The answer is "
        "<math><mn>42</mn></math>.</p><!-- trailing --></div>"
    )
    md = to_markdown(LH.fromstring(html), BASE)
    assert "The answer is" in md
    assert "$42$" in md
    # Comments are not content and should be dropped, not rendered.
    assert "editorial note" not in md
    assert "trailing" not in md


def test_extract_image_urls_survives_comment_nodes():
    html = (
        '<div><!-- c --><img src="img/a.png"/><p>x</p>'
        '<img src="https://cdn.example/b.png"/></div>'
    )
    urls = extract_image_urls(LH.fromstring(html), BASE)
    assert urls == [
        "https://openstax.org/books/chemistry-2e/pages/img/a.png",
        "https://cdn.example/b.png",
    ]
