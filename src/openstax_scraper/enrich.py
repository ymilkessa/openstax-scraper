"""Generic enrichment & quality signals.

Runs on any :class:`~openstax_scraper.models.PageRecord` regardless of which
site adapter produced it — it depends only on the record's text, never on
OpenStax specifics. It fills the three fields the parser leaves blank:

* ``language``          — cheap ``langdetect`` heuristic (expect ``"en"``)
* ``reading_time_min``  — ``word_count / 200`` words-per-minute, rounded
* ``keywords``          — offline RAKE/TF-IDF-style extraction via ``yake``

Everything here is **offline and deterministic** (the ``langdetect`` RNG is
seeded). The optional Claude keyword pass (``--keywords=llm``) is a separate,
flag-gated concern and is intentionally *not* wired in here.

The structural signals (``char_count``, ``word_count``, ``math_density``,
``n_images`` …) are computed by the parser at extraction time, so this module
deliberately does not recompute them.
"""

from __future__ import annotations

import logging
import re
import yake
from langdetect import DetectorFactory, detect

from .models import PageRecord

log = logging.getLogger(__name__)

WORDS_PER_MINUTE = 200
_MIN_CHARS_FOR_DETECTION = 40  # below this, language/keyword signals are noise.

# Strip math spans, markdown links/images, and markdown punctuation so language
# detection and keyword extraction see prose, not LaTeX or markup syntax.
_MATH_RE = re.compile(r"\${1,2}.*?\${1,2}", re.S)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)")
_MD_PUNCT_RE = re.compile(r"[#*_`>|~\[\]()]+")


def _plain_text(text: str) -> str:
    """Markdown+LaTeX body -> plain prose for analysis."""
    t = _MATH_RE.sub(" ", text)
    t = _MD_LINK_RE.sub(" ", t)
    t = _MD_PUNCT_RE.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def detect_language(plain: str) -> str | None:
    """Best-effort ISO-639-1 language code, or ``None`` if undetectable."""
    if len(plain) < _MIN_CHARS_FOR_DETECTION:
        return None
    try:
        DetectorFactory.seed = 0  # deterministic output across runs
        return detect(plain)
    except Exception as exc:  # LangDetectException, or langdetect missing
        log.debug("language detection failed: %s", exc)
        return None


def reading_time_min(word_count: int) -> float:
    """Estimated reading time in minutes (``word_count / 200``, 1 decimal)."""
    if word_count <= 0:
        return 0.0
    return round(word_count / WORDS_PER_MINUTE, 1)


def extract_keywords(plain: str, *, max_n: int = 8) -> list[str]:
    """Offline keyword extraction (unigrams + bigrams) via ``yake``.

    Returns up to ``max_n`` lower-cased, de-duplicated keyphrases ordered best
    first. Degrades to ``[]`` on very short text or if ``yake`` is unavailable.
    """
    if len(plain) < _MIN_CHARS_FOR_DETECTION:
        return []

    extractor = yake.KeywordExtractor(lan="en", n=2, dedupLim=0.9, top=max_n * 3)
    # yake returns (keyword, score) with *lower* score = more relevant.
    pairs = sorted(extractor.extract_keywords(plain), key=lambda p: p[1])

    keywords: list[str] = []
    seen: set[str] = set()
    for phrase, _score in pairs:
        kw = phrase.strip().lower()
        if not kw or kw in seen:
            continue
        seen.add(kw)
        keywords.append(kw)
        if len(keywords) >= max_n:
            break
    return keywords


def enrich_page(page: PageRecord, *, keywords_mode: str = "heuristic") -> PageRecord:
    """Populate ``language``, ``reading_time_min`` and ``keywords`` in place.

    ``keywords_mode``:
      * ``"heuristic"`` (default) — offline ``yake`` extraction.
      * ``"none"``                — leave keywords empty.
      * ``"llm"``                 — left empty here; the LLM pass is a separate,
        flag-gated component so the core pipeline stays LLM-free.
    """
    plain = _plain_text(page.body_text)
    page.language = detect_language(plain)
    page.reading_time_min = reading_time_min(page.word_count)
    if keywords_mode == "heuristic":
        page.keywords = extract_keywords(plain)
    else:
        page.keywords = []
    return page
