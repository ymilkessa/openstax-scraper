"""Question/answer collection (the ``--get-qa`` path).

A sibling to :class:`~openstax_scraper.crawler.Crawler` for a different goal:
instead of emitting one record per page, it emits one record per
**problem<->solution pair**. The hard part — solutions cover only some problems,
are numbered out of order, and the manuals live in unpredictable places — is
handled by following the back-reference link OpenStax puts on every solution
number (the ``os-number`` anchor that points at the problem element). So the
flow is:

    seed page
      -> adapter.discover_solutions_pages(seed, html, llm)   (LLM picks the pages)
      -> for each solutions page:
           adapter.extract_solution_blocks(page)             (solution + back-link)
           -> fetch the linked question page (cached, fetched once)
           -> adapter.extract_question_block(page, fragment) (the problem)
           -> QuestionAndAnswer(question, answer, ...)
      -> QAResult(pairs, stats)

Like the crawler, it stays generic over the fetcher and isolates per-page
failures: a solutions page that 404s, or a solution whose problem can't be
located, is counted and skipped — it never aborts the run. Writing is done by
the caller, not here.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .models import QuestionAndAnswer, Source, content_hash, stable_id

log = logging.getLogger(__name__)


@dataclass
class QAStats:
    solution_pages: int = 0   # solutions-manual pages the LLM identified
    pairs: int = 0            # QuestionAndAnswer records emitted
    unresolved: int = 0       # solutions whose problem page/element wasn't found
    duplicates: int = 0       # same (question page, fragment) reached twice
    failed_pages: int = 0     # solutions pages that failed to fetch


@dataclass
class QAResult:
    pairs: list[QuestionAndAnswer] = field(default_factory=list)
    stats: QAStats = field(default_factory=QAStats)


class QACollector:
    """Collects problem/solution pairs from a book's solutions manuals.

    ``adapter`` is the OpenStax adapter; ``fetcher`` is anything with
    ``fetch(url) -> FetchResult``; ``llm`` is anything with
    ``complete(system, user) -> str`` (used only for page discovery).
    """

    def __init__(self, adapter, fetcher, llm):
        self.adapter = adapter
        self.fetcher = fetcher
        self.llm = llm

    def _get(self, url: str, cache: dict[str, str]) -> str | None:
        """Fetch ``url`` once, caching the body (question pages recur often)."""
        if url in cache:
            return cache[url]
        res = self.fetcher.fetch(url)
        if not res.ok:
            log.warning("skip (fetch failed) %s: %s", url, res.error)
            return None
        cache[url] = res.html
        return res.html

    @staticmethod
    def _source(book: str, slug: str) -> Source:
        """Source for a question, derived from its page slug (book/chapter/section)."""
        chapter = slug.split("-", 1)[0] if slug and slug[0].isdigit() else None
        section = None
        m = re.match(r"^(\d+)-(\d+)-", slug)
        if m:
            section = f"{m.group(1)}.{m.group(2)}"
        return Source(
            site="openstax", book=book, chapter=chapter,
            section=section, page_slug=slug,
        )

    def run(self, seed_url: str, seed_html: str) -> QAResult:
        """Collect every resolvable Q&A pair in the book seeded at ``seed_url``."""
        result = QAResult()
        book, _ = self.adapter.parse_url(seed_url)
        solution_urls = self.adapter.discover_solutions_pages(
            seed_url, seed_html, llm=self.llm
        )
        result.stats.solution_pages = len(solution_urls)
        if not solution_urls:
            log.info("No solutions manuals found; nothing to collect.")
            return result

        # Question pages are shared across many solutions, so cache aggressively.
        # Seed the cache with the page we already hold.
        html_cache: dict[str, str] = {seed_url: seed_html}
        seen_ids: set[str] = set()

        for sol_url in solution_urls:
            html = self._get(sol_url, html_cache)
            if html is None:
                result.stats.failed_pages += 1
                continue
            for block in self.adapter.extract_solution_blocks(sol_url, html):
                self._pair(book, sol_url, block, html_cache, seen_ids, result)

        log.info(
            "qa done: %d pair(s) from %d page(s), %d unresolved, %d dup, %d failed page(s)",
            result.stats.pairs, result.stats.solution_pages,
            result.stats.unresolved, result.stats.duplicates,
            result.stats.failed_pages,
        )
        return result

    def _pair(self, book, sol_url, block, html_cache, seen_ids, result) -> None:
        """Resolve one solution block to its problem and append a QA record."""
        question_url = self.adapter.page_url(book or "", block.question_slug)
        q_html = self._get(question_url, html_cache)
        if q_html is None:
            result.stats.unresolved += 1
            return
        question_md = self.adapter.extract_question_block(
            question_url, q_html, block.fragment
        )
        if not question_md:
            log.debug("unresolved: no element #%s on %s", block.fragment, question_url)
            result.stats.unresolved += 1
            return

        qa_id = stable_id(question_url, block.fragment)
        if qa_id in seen_ids:
            result.stats.duplicates += 1
            return
        seen_ids.add(qa_id)
        result.pairs.append(QuestionAndAnswer(
            id=qa_id,
            question=question_md,
            answer=block.answer_md,
            source=self._source(book or "", block.question_slug),
            question_url=question_url,
            answer_url=sol_url,
            question_fragment=block.fragment,
            label=block.label,
            content_hash=content_hash(question_md + "\n---\n" + block.answer_md),
        ))
        result.stats.pairs += 1
