"""Crawler / orchestrator.

Wires the pieces into a whole-book run while staying **generic over the site
adapter** — it speaks only the :class:`~openstax_scraper.adapters.base.SiteAdapter`
interface and never imports OpenStax specifics:

    seed URL
      -> adapter.discover_pages()          (TOC -> ordered, deduped frontier)
      -> per page: classify -> fetch -> parse -> enrich
      -> content-hash dedup, crawl limits, per-page error isolation
      -> CrawlResult(pages, stats)

Writing is intentionally *not* done here — the caller passes the result to
``writers.upsert_jsonl`` so the crawl and the (idempotent) persistence layers
stay separable and independently testable.

Resilience: a page that 404s, times out, or throws during parsing is logged and
skipped; one bad page never aborts the run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .config import Config
from .enrich import enrich_page
from .models import PageRecord

log = logging.getLogger(__name__)


@dataclass
class CrawlStats:
    discovered: int = 0   # URLs in the frontier (after the max-pages cap)
    fetched: int = 0      # pages successfully fetched + parsed
    pages_kept: int = 0    # PageRecords emitted
    skipped: int = 0       # classified out (front/back matter, excluded types)
    failed: int = 0        # fetch or parse errors
    duplicates: int = 0    # identical body reached by a second URL


@dataclass
class CrawlResult:
    pages: list[PageRecord] = field(default_factory=list)
    stats: CrawlStats = field(default_factory=CrawlStats)


class Crawler:
    """Drives a single-book crawl from a seed URL.

    ``adapter`` is any :class:`SiteAdapter`; ``fetcher`` is anything exposing a
    ``fetch(url) -> FetchResult`` method (the real :class:`Fetcher`, or a fake in
    tests).
    """

    def __init__(self, adapter, fetcher, config: Config):
        self.adapter = adapter
        self.fetcher = fetcher
        self.cfg = config

    def _frontier(self, seed_url: str, seed_html: str) -> list[str]:
        """Ordered, deduped page URLs to crawl, seed first, capped at max_pages.

        When ``cfg.chapters`` is non-empty, the discovered frontier is narrowed
        to those chapters' pages — those whose final URL slug begins
        ``<chapter>-`` for any listed chapter (so ``(11,)`` keeps ``11-1-...``,
        ``11-2-...``, ``11-review-...`` but not ``1-...`` or ``110-...``; ``(1, 2)``
        keeps both chapters). The seed page itself is always kept so its
        already-fetched body can be reused.
        """
        discovered = self.adapter.discover_pages(seed_url, seed_html)
        if self.cfg.chapters:
            prefixes = tuple(f"{c}-" for c in self.cfg.chapters)
            discovered = [
                u for u in discovered
                if u.rstrip("/").rsplit("/", 1)[-1].startswith(prefixes)
            ]
        ordered, seen = [], set()
        for url in [seed_url, *discovered]:
            if url not in seen:
                seen.add(url)
                ordered.append(url)
        return ordered[: self.cfg.max_pages]

    def run(self, seed_url: str) -> CrawlResult:
        result = CrawlResult()
        seed = self.fetcher.fetch(seed_url)
        if not seed.ok:
            log.error("could not fetch seed %s: %s", seed_url, seed.error)
            result.stats.failed += 1
            return result

        frontier = self._frontier(seed_url, seed.html)
        result.stats.discovered = len(frontier)
        log.info("frontier: %d page(s) to crawl", len(frontier))

        # Reuse the already-fetched seed body instead of fetching it twice.
        html_cache = {seed_url: seed.html}
        seen_hashes: set[str] = set()

        for url in frontier:
            cls = self.adapter.classify(url, "")
            if not cls.keep_page:
                log.debug("skip (non-content): %s", url)
                result.stats.skipped += 1
                continue
            if self.cfg.include_types and cls.content_type not in self.cfg.include_types:
                log.debug("skip (type %s excluded): %s", cls.content_type, url)
                result.stats.skipped += 1
                continue

            html = html_cache.pop(url, None)
            if html is None:
                res = self.fetcher.fetch(url)
                if not res.ok:
                    log.warning("skip (fetch failed) %s: %s", url, res.error)
                    result.stats.failed += 1
                    continue
                html = res.html

            try:
                page = self.adapter.parse_page(url, html)
            except Exception as exc:  # one bad page must not abort the run
                log.warning("skip (parse failed) %s: %s", url, exc)
                result.stats.failed += 1
                continue

            result.stats.fetched += 1

            if page is not None:
                if page.content_hash and page.content_hash in seen_hashes:
                    log.debug("skip (duplicate body) %s", url)
                    result.stats.duplicates += 1
                    continue
                if page.content_hash:
                    seen_hashes.add(page.content_hash)
                enrich_page(page, keywords_mode=self.cfg.keywords_mode)
                result.pages.append(page)
                result.stats.pages_kept += 1

        log.info(
            "crawl done: %d kept, %d skipped, %d failed, %d dup",
            result.stats.pages_kept, result.stats.skipped,
            result.stats.failed, result.stats.duplicates,
        )
        return result
