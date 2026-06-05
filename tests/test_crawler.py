"""Crawler smoke test with a fake fetcher (no network).

Serves committed fixtures for a few Calculus Vol 1 pages and an error for every
other URL in the discovered TOC, proving the crawler: discovers the frontier
from the seed's preloaded state, parses the pages it can fetch, enriches them,
and isolates fetch failures instead of crashing.
"""

from openstax_scraper.adapters import OpenStaxAdapter
from openstax_scraper.config import Config
from openstax_scraper.crawler import Crawler
from openstax_scraper.fetcher import FetchResult

# Canonical URL -> fixture file for the pages we can serve.
SERVED = {
    "https://openstax.org/books/calculus-volume-1/pages/1-introduction":
        "calc1_1-introduction.html",
    "https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions":
        "calc1_1-1-review-of-functions.html",
    "https://openstax.org/books/calculus-volume-1/pages/1-review-exercises":
        "calc1_1-review-exercises.html",
}
SEED = "https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions"


class FakeFetcher:
    """Returns fixture HTML for known URLs, an error result otherwise."""

    def __init__(self, fixtures):
        self.bodies = {url: fixtures[name][0] for url, name in SERVED.items()}
        self.calls = 0

    def fetch(self, url: str) -> FetchResult:
        self.calls += 1
        if url in self.bodies:
            return FetchResult(url, status=200, html=self.bodies[url])
        return FetchResult(url, status=404, error="HTTP 404")


def _run(fixtures, **cfg_kwargs):
    cfg = Config(book_url=SEED, **cfg_kwargs)
    fetcher = FakeFetcher(fixtures)
    return Crawler(OpenStaxAdapter(), fetcher, cfg).run(SEED), fetcher


def test_crawler_discovers_and_parses_served_pages(fixtures):
    result, _ = _run(fixtures, max_pages=1000)

    # All three served pages are kept; bodies all differ so none are deduped.
    kept_slugs = {p.source.page_slug for p in result.pages}
    assert kept_slugs == {"1-introduction", "1-1-review-of-functions", "1-review-exercises"}
    assert result.stats.pages_kept == 3

    # Practice problems are kept inline in the page body, not split out: the
    # review-exercises page's body is substantial (it is mostly problems).
    review = next(p for p in result.pages if p.source.page_slug == "1-review-exercises")
    assert review.word_count > 100

    # The unfetchable TOC pages were isolated, not fatal.
    assert result.stats.failed > 0
    assert result.stats.discovered > 50  # whole-book frontier from preloaded state


def test_crawler_enriches_kept_pages(fixtures):
    result, _ = _run(fixtures, max_pages=1000)
    page = next(p for p in result.pages if p.source.page_slug == "1-1-review-of-functions")
    assert page.language == "en"
    assert page.reading_time_min and page.reading_time_min > 0
    assert page.keywords  # heuristic keywords populated by default


def test_max_pages_caps_the_frontier(fixtures):
    # Only the first frontier page (the seed) is processed.
    result, fetcher = _run(fixtures, max_pages=1)
    assert result.stats.discovered == 1
    assert result.stats.pages_kept == 1
    assert result.pages[0].source.page_slug == "1-1-review-of-functions"


def test_chapter_filter_narrows_the_frontier(fixtures):
    # Chapter 1: every served fixture is a chapter-1 page, so all are kept.
    result, _ = _run(fixtures, chapters=(1,))
    assert {p.source.page_slug for p in result.pages} == {
        "1-introduction", "1-1-review-of-functions", "1-review-exercises"}
    assert all(p.source.chapter == "1" for p in result.pages)

    # A chapter with no pages collapses the frontier to just the (kept) seed,
    # proving the 50+ whole-book TOC entries were filtered out.
    result, _ = _run(fixtures, chapters=(99,))
    assert result.stats.discovered == 1


def test_multiple_chapters_filter_the_frontier(fixtures):
    # An empty chapter list crawls the whole book...
    whole, _ = _run(fixtures, chapters=())
    assert whole.stats.discovered > 50

    # ...while a multi-chapter list keeps the union of those chapters' pages.
    # Only chapter 1 is served here, but chapter 2's TOC entries survive the
    # filter (they just 404 on fetch), so the frontier is larger than chapter 1
    # alone yet far smaller than the whole book.
    one, _ = _run(fixtures, chapters=(1,))
    two, _ = _run(fixtures, chapters=(1, 2))
    assert one.stats.discovered < two.stats.discovered < whole.stats.discovered


def test_include_types_filter(fixtures):
    result, _ = _run(fixtures, max_pages=1000, include_types=("chapter_intro",))
    kept = {p.content_type for p in result.pages}
    assert kept == {"chapter_intro"}  # the two textbook_section pages filtered out
