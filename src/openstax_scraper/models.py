"""Record types emitted by the pipeline.

Two record types, two output files:

* ``PageRecord`` -> page_contents.jsonl (the cleaned body of a content page) —
  the **default** output.
* ``QuestionAndAnswer`` -> questions_and_answers.jsonl (a practice problem paired
  with its worked solution) — emitted **only** under ``--get-qa``.

Practice problems are *not* split out of ``PageRecord``: in the default crawl,
OpenStax problems have no predictable structure (they appear in groups, carry
sub-problems, and aren't cleanly numbered), so they are kept inline in the page
body markdown. The ``--get-qa`` path is different: it pairs problems with
solutions by following the back-reference link every solution carries (the
``os-number`` anchor pointing at the problem's id), which sidesteps the
numbering/structure problem entirely.

``to_dict()`` produces the exact JSON shape documented in the JSON Schemas in
``schemas/``. Fields populated only by later stages (enrichment, keywords,
``fetched_at``) default to ``None``/empty so the parser can construct fully-typed
records up front.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Optional

from . import SCRAPER_VERSION


def stable_id(*parts: str) -> str:
    """Deterministic id from its parts -> SHA1 hex. Drives idempotency."""
    return hashlib.sha1("\x1f".join(parts).encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    """Hash of normalized body text, for change detection across re-runs."""
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()


@dataclass
class Source:
    site: str
    book: str
    book_title: Optional[str] = None
    chapter: Optional[str] = None
    section: Optional[str] = None
    page_slug: Optional[str] = None


@dataclass
class PageRecord:
    id: str
    url: str
    title: str
    body_text: str
    source: Source
    content_type: str
    body_format: str = "markdown"

    # Structural signals filled in by the parser (cheap, deterministic)
    char_count: int = 0
    word_count: int = 0
    math_density: float = 0.0
    n_images: int = 0
    image_urls: list[str] = field(default_factory=list)

    # Enrichment fields
    language: Optional[str] = None
    reading_time_min: Optional[float] = None
    keywords: list[str] = field(default_factory=list)

    content_hash: str = ""
    fetched_at: Optional[str] = None
    scraper_version: str = SCRAPER_VERSION

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class QuestionAndAnswer:
    """A practice problem paired with its worked solution (``--get-qa`` output).

    Both ``question`` and ``answer`` are Markdown strings produced by the same
    math-aware HTML->Markdown pass as ``PageRecord.body_text`` (MathML becomes
    LaTeX). The pair is discovered by following the solution's ``os-number``
    back-link to the problem element, so the two halves may live on different
    pages: ``answer_url`` is the solutions-manual page, ``question_url`` is
    wherever the problem is stated (an exercises page, or even a mid-chapter
    "Try It"/"Challenge" on a content page).
    """

    id: str
    question: str
    answer: str
    source: Source
    question_url: str
    answer_url: str
    question_fragment: str          # element id of the problem on the question page
    label: Optional[str] = None     # the solution's displayed number ("Go to 5" -> "5")
    content_hash: str = ""
    fetched_at: Optional[str] = None
    scraper_version: str = SCRAPER_VERSION

    def to_dict(self) -> dict:
        return asdict(self)
