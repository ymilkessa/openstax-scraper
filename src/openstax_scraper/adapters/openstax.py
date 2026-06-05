"""OpenStax site adapter.

All OpenStax-specific knowledge lives here. Grounded in direct inspection of the
rendered HTML:

* Content is server-side rendered (no JS execution needed).
* The page body is the single ``<div data-type="page">`` (sections/intros) or
  ``<div data-type="composite-page">`` (chapter review / EOC).
* Exercises are ``<div data-type="exercise">`` wrapping a ``data-type="problem"``
  and optional ``data-type="solution"``. Practice problems have no predictable
  structure (groups, sub-problems, irregular numbering), so we do **not** split
  them into separate records — they are kept inline in the page body markdown
  alongside worked examples and notes.
* Math is MathML (converted to LaTeX by :mod:`openstax_scraper.mathml`).
* ``window.__PRELOADED_STATE__`` holds the full ordered book TOC.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from lxml import etree
from lxml import html as LH

from ..htmlmd import extract_image_urls, to_markdown
from ..models import (
    PageRecord,
    Source,
    content_hash,
    stable_id,
)
from ..prompts import load_prompt
from .base import PageClass

log = logging.getLogger(__name__)

_DOMAIN = "openstax.org"
_BOOK_RE = re.compile(r"/books/([^/]+)/pages/([^/?#]+)")
_STATE_MARKER = "window.__PRELOADED_STATE__"
# Bare ``chapter-N`` slugs are the per-chapter back-of-book *answer-key* pages
# (``toc_target_type: answer-key`` in the TOC), not numbered sections — those are
# ``N-M-...``. They are real, fetchable pages, so discovery keeps them, but we
# skip them by default since answer-key linking is out of v1 scope.
_ANSWER_KEY_SLUG_RE = re.compile(r"^chapter-\d+$")
# Page-slug fragments marking skippable front/back matter (no teaching content).
_SKIP_SLUGS = (
    "preface", "index", "answer-key", "-references",
    "about-", "acknowledg",
)

# --- Solutions-manual discovery (LLM) -------------------------------------------
# System prompt for the cheap model that reads a TOC and names the solution pages.
_SOLUTIONS_SYSTEM = (
    "You are a precise data-extraction assistant. You read textbook tables of "
    "contents and reply with only a JSON array of page slugs — no prose."
)
_TOC_PLACEHOLDER = "{{TOC}}"
_TAG_RE = re.compile(r"<[^>]+>")
# An answer/solution number is rendered as an <a aria-label="Go to N"> back-link
# to the problem it solves; this is the anchor we key the whole pairing on.
_GO_TO_PREFIX = "Go to"


@dataclass
class SolutionBlock:
    """One worked solution lifted off a solutions-manual page.

    ``answer_md`` is the full solution block (the ``os-number`` back-link plus the
    solution body) as Markdown. ``question_slug`` + ``fragment`` locate the
    problem this solution answers: the page slug to fetch and the element id on
    that page.
    """

    answer_md: str
    question_slug: str
    fragment: str
    label: str | None = None


def _ln(el) -> str:
    return etree.QName(el.tag).localname


def _strip_tags(text: str | None) -> str:
    """Plain-text of a TOC title (titles embed ``<span>`` markup)."""
    return " ".join(_TAG_RE.sub(" ", text or "").split())


def _word_count(text: str) -> int:
    return len(re.findall(r"\b\w[\w'-]*\b", text))


def _math_density(text: str, word_count: int) -> float:
    """Math segments per word: count of ``$...$`` + ``$$...$$`` spans / word_count.

    Each block span ``$$...$$`` contributes two ``$$`` runs; each inline span
    ``$...$`` contributes two lone ``$``. ``count("$")`` includes the dollars
    inside blocks, so subtract them out (``count("$$") * 2``) before halving the
    remainder into inline spans.
    """
    if word_count == 0:
        return 0.0
    n_block_runs = text.count("$$")
    block_spans = n_block_runs // 2
    inline_spans = (text.count("$") - n_block_runs * 2) // 2
    return round((block_spans + inline_spans) / word_count, 4)


class OpenStaxAdapter:
    """Parses OpenStax book pages into PageRecord objects (problems kept inline)."""

    site = "openstax"
    domain = _DOMAIN

    # ---- URL helpers -------------------------------------------------------
    @staticmethod
    def parse_url(url: str) -> tuple[str | None, str | None]:
        """Return ``(book_slug, page_slug)`` from a /books/.../pages/... URL."""
        m = _BOOK_RE.search(urlparse(url).path)
        return (m.group(1), m.group(2)) if m else (None, None)

    @classmethod
    def page_url(cls, book: str, slug: str) -> str:
        """Build the canonical URL for a ``(book, page_slug)`` pair."""
        return f"https://{cls.domain}/books/{book}/pages/{slug}"

    @staticmethod
    def seed_url(book_url: str) -> str | None:
        """Normalize any in-book URL to that book's ``/pages/preface`` page.

        Discovery only needs *some* page of the book, because every page embeds
        the full TOC in ``__PRELOADED_STATE__``. Rather than trust whatever slug
        the caller pasted (it may be stale or even invalid), we drop everything
        after ``/pages/`` and seed from ``preface`` — a page every OpenStax book
        is guaranteed to have at ``/books/<book>/pages/preface``. Returns
        ``None`` if the input isn't a recognizable ``/books/<book>`` URL.
        """
        parts = urlparse(book_url)
        base = parts.path.split("/pages/", 1)[0].rstrip("/")
        if not re.fullmatch(r"/books/[^/]+", base):
            return None
        scheme = parts.scheme or "https"
        netloc = parts.netloc or _DOMAIN
        return f"{scheme}://{netloc}{base}/pages/preface"

    def is_internal(self, url: str, book: str | None = None) -> bool:
        p = urlparse(url)
        if p.netloc and self.domain not in p.netloc:
            return False
        b, _ = self.parse_url(url)
        if b is None:
            return False
        return book is None or b == book

    # ---- Discovery ---------------------------------------------------------
    def discover_pages(self, seed_url: str, raw_html: str) -> list[str]:
        """Ordered, deduplicated content-page URLs from __PRELOADED_STATE__.

        Only *leaf* nodes of the book TOC tree are emitted; chapter/unit
        container nodes (which 404 if fetched) are descended into but never
        produce a URL. Falls back to in-content links if the preloaded state is
        unavailable or unparseable.
        """
        book, _ = self.parse_url(seed_url)
        slugs = self._page_slugs_from_state(raw_html)
        if slugs and book:
            base = f"https://{self.domain}/books/{book}/pages/"
            seen, urls = set(), []
            for slug in slugs:
                if slug in seen:
                    continue
                seen.add(slug)
                urls.append(base + slug)
            return urls
        return self._links_fallback(seed_url, raw_html, book)

    @staticmethod
    def _state_blob(raw_html: str) -> str | None:
        """Extract the ``__PRELOADED_STATE__`` JSON via balanced-brace scanning.

        Regexes are unreliable here because the object is large and followed by
        other script content; we instead scan from the first ``{`` and track
        brace depth, respecting JSON string/escape context.
        """
        i = raw_html.find(_STATE_MARKER)
        if i == -1:
            return None
        start = raw_html.find("{", i)
        if start == -1:
            return None
        depth, in_str, esc = 0, False, False
        for j in range(start, len(raw_html)):
            ch = raw_html[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return raw_html[start : j + 1]
        return None

    @staticmethod
    def _toc_root(state):
        """Locate the ordered TOC tree within the preloaded state.

        Primary: the known ``content.book.tree`` path. Fallback: the first dict
        anywhere in the state carrying a list-valued ``contents`` (the tree
        root), so a reshuffle of the *surrounding* keys doesn't break discovery.
        """
        try:
            tree = state["content"]["book"]["tree"]
            if isinstance(tree, dict):
                return tree
        except (KeyError, TypeError):
            pass
        queue = [state]
        while queue:
            node = queue.pop(0)
            if isinstance(node, dict):
                if isinstance(node.get("contents"), list):
                    return node
                queue.extend(node.values())
            elif isinstance(node, list):
                queue.extend(node)
        return None

    @classmethod
    def _page_slugs_from_state(cls, raw_html: str) -> list[str]:
        """Ordered slugs of *fetchable* pages from the book TOC tree.

        The preloaded state nests pages under chapter/unit **container** nodes
        that are not themselves pages (they 404). A container is any node
        carrying a ``contents`` list: we descend into it but never emit its own
        slug. A node with a ``slug`` and no ``contents`` is a real, fetchable
        page — this includes the per-chapter answer-key pages, whose slugs look
        like ``chapter-3``. Walking only the TOC tree also avoids unrelated
        ``slug`` values elsewhere in the state (e.g. ``content.params.book``).
        """
        blob = cls._state_blob(raw_html)
        if not blob:
            return []
        try:
            state = json.loads(blob)
        except json.JSONDecodeError:
            return []  # malformed -> caller falls back to in-page link scraping
        tree = cls._toc_root(state)
        if tree is None:
            return []
        slugs: list[str] = []

        def walk(node):
            if isinstance(node, dict):
                children = node.get("contents")
                if isinstance(children, list):
                    for child in children:  # container node: descend, skip slug
                        walk(child)
                elif isinstance(node.get("slug"), str):
                    slugs.append(node["slug"])  # leaf node: a real page
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(tree)
        return slugs

    def _links_fallback(self, seed_url, raw_html, book) -> list[str]:
        doc = LH.fromstring(raw_html)
        urls, seen = [], set()
        for a in doc.iter("a"):
            href = a.get("href")
            if not href:
                continue
            full = urljoin(seed_url, href)
            full = full.split("#")[0]
            if self.is_internal(full, book) and full not in seen:
                seen.add(full)
                urls.append(full)
        return urls

    # ---- Solutions-manual discovery (LLM) ----------------------------------
    @classmethod
    def _toc_entries_from_state(cls, raw_html: str) -> list[dict]:
        """Flatten the book TOC into ordered entries for the LLM to read.

        Each entry is ``{depth, slug, title, is_leaf, target_type}``. Container
        nodes (chapters, "Answer Key", …) get ``slug=None`` and ``is_leaf=False``
        so the prompt can show structure while making clear only leaf pages are
        fetchable. ``target_type`` surfaces the TOC's own hint (e.g.
        ``answer-key``) as one more signal for the model.
        """
        blob = cls._state_blob(raw_html)
        if not blob:
            return []
        try:
            state = json.loads(blob)
        except json.JSONDecodeError:
            return []
        tree = cls._toc_root(state)
        if tree is None:
            return []
        entries: list[dict] = []

        def walk(node, depth):
            if isinstance(node, dict):
                children = node.get("contents")
                title = _strip_tags(node.get("title"))
                if isinstance(children, list):
                    entries.append({"depth": depth, "slug": None, "title": title,
                                    "is_leaf": False,
                                    "target_type": node.get("toc_target_type")})
                    for child in children:
                        walk(child, depth + 1)
                elif isinstance(node.get("slug"), str):
                    entries.append({"depth": depth, "slug": node["slug"],
                                    "title": title, "is_leaf": True,
                                    "target_type": node.get("toc_target_type")})
            elif isinstance(node, list):
                for item in node:
                    walk(item, depth)

        walk(tree, 0)
        return entries

    @staticmethod
    def _render_toc(entries: list[dict]) -> str:
        """Indented text view of the TOC for the discovery prompt."""
        lines = []
        for e in entries:
            indent = "  " * e["depth"]
            if e["is_leaf"]:
                hint = f" [target={e['target_type']}]" if e["target_type"] else ""
                lines.append(f'{indent}- slug={e["slug"]} | {e["title"]}{hint}')
            else:
                lines.append(f'{indent}- (section) {e["title"]}')
        return "\n".join(lines)

    @staticmethod
    def _parse_slug_list(raw: str) -> list[str]:
        """Pull a JSON array of slug strings out of the model's reply."""
        match = re.search(r"\[.*\]", raw, re.S)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        return [s.strip() for s in data if isinstance(s, str) and s.strip()]

    def discover_solutions_pages(self, seed_url: str, raw_html: str, *, llm) -> list[str]:
        """LLM-discovered solutions-manual page URLs for the book.

        Mirrors :meth:`discover_pages`, but instead of returning *every* content
        page it asks ``llm`` to pick out the solutions-manual / answer-key pages
        from the TOC (their names and placement are too inconsistent to hardcode).
        ``llm`` is any object with ``complete(system, user) -> str``. The model's
        slugs are intersected with the real leaf slugs, so a hallucinated slug is
        dropped rather than fetched. Returns ``[]`` for books with no manual.
        """
        book, _ = self.parse_url(seed_url)
        entries = self._toc_entries_from_state(raw_html)
        if not entries or not book:
            return []
        leaves = {e["slug"] for e in entries if e["is_leaf"]}
        user = load_prompt("discover_solutions.md").replace(
            _TOC_PLACEHOLDER, self._render_toc(entries)
        )
        reply = llm.complete(system=_SOLUTIONS_SYSTEM, user=user)
        seen, urls = set(), []
        for slug in self._parse_slug_list(reply):
            if slug in leaves and slug not in seen:
                seen.add(slug)
                urls.append(self.page_url(book, slug))
        log.info("LLM identified %d solutions-manual page(s)", len(urls))
        return urls

    # ---- Question/answer pairing -------------------------------------------
    def extract_solution_blocks(self, url: str, raw_html: str) -> list[SolutionBlock]:
        """Every worked solution on a solutions-manual page.

        Each solution's number is an ``<a aria-label="Go to N">`` back-link to the
        problem it answers; we key on those anchors. The anchor's **parent** is the
        solution container (number + body), which we render to Markdown. The link
        target — ``data-page-slug`` + ``data-page-fragment`` (falling back to the
        ``slug#fragment`` href) — tells us which page/element holds the problem.
        Anchors missing a resolvable target are skipped.
        """
        doc = LH.fromstring(raw_html)
        tree = doc.getroottree()
        anchors = doc.xpath(
            '//a[starts-with(normalize-space(@aria-label), "Go to")]'
        )
        blocks: list[SolutionBlock] = []
        # Dedup parents by their xpath path, not ``id()``: lxml hands out
        # throwaway element wrappers, so ``id()`` is neither stable nor unique
        # (a reused address would silently drop a distinct solution).
        seen_parents: set[str] = set()
        for a in anchors:
            slug = a.get("data-page-slug")
            fragment = a.get("data-page-fragment")
            if not slug or not fragment:
                href = a.get("href") or ""
                if "#" in href:
                    href_slug, _, href_frag = href.partition("#")
                    slug = slug or (href_slug.rsplit("/", 1)[-1] or None)
                    fragment = fragment or (href_frag or None)
            if not slug or not fragment:
                continue
            parent = a.getparent()
            if parent is None:
                continue
            path = tree.getpath(parent)
            if path in seen_parents:
                continue
            seen_parents.add(path)
            aria = (a.get("aria-label") or "").strip()
            label = aria[len(_GO_TO_PREFIX):].strip() if aria.startswith(_GO_TO_PREFIX) else None
            label = label or (a.text or "").strip() or None
            answer_md = to_markdown(copy.deepcopy(parent), url)
            blocks.append(SolutionBlock(answer_md, slug, fragment, label))
        return blocks

    def extract_question_block(
        self, url: str, raw_html: str, fragment: str
    ) -> str | None:
        """Markdown of the problem element identified by ``fragment`` (its id).

        Returns ``None`` if no element on the page carries that id (e.g. the
        solution references a problem that has since moved).
        """
        doc = LH.fromstring(raw_html)
        els = doc.xpath("//*[@id=$frag]", frag=fragment)
        if not els:
            return None
        return to_markdown(copy.deepcopy(els[0]), url)

    # ---- Classification ----------------------------------------------------
    def classify(self, url: str, raw_html: str) -> PageClass:
        _, slug = self.parse_url(url)
        slug = slug or ""
        if any(s in slug for s in _SKIP_SLUGS) or _ANSWER_KEY_SLUG_RE.match(slug):
            return PageClass("front_back_matter", keep_page=False)
        if slug.endswith("-key-terms"):
            return PageClass("glossary", keep_page=True)
        if slug.endswith("-key-equations"):
            return PageClass("reference", keep_page=True)
        if slug.endswith("-key-concepts"):
            return PageClass("chapter_summary", keep_page=True)
        if slug.endswith("-introduction") or "-introduction" in slug:
            return PageClass("chapter_intro", keep_page=True)
        # Default: a regular content page. Exercise/problem pages (whose slugs
        # vary by book — ``-review-exercises``, ``-homework``, ``-practice``,
        # ``-review-questions`` …) are *not* singled out: we treat their problems
        # as ordinary inline content, so they're just ``textbook_section`` pages
        # like any other.
        return PageClass("textbook_section", keep_page=True)

    # ---- Parsing -----------------------------------------------------------
    def _content_root(self, doc):
        roots = doc.xpath(
            '//*[@data-type="page" or @data-type="composite-page"]'
        )
        return roots[0] if roots else None

    @staticmethod
    def _title(doc, slug: str) -> tuple[str, str | None]:
        """(page_title, book_title) from <title>, with body-title fallback."""
        titles = doc.xpath("//title/text()")
        if titles:
            raw = titles[0].split(" | ")[0].strip()
            if " - " in raw:
                page_title, book_title = raw.rsplit(" - ", 1)
                return page_title.strip(), book_title.strip()
            return raw, None
        dt = doc.xpath('//*[@data-type="document-title"]//text()')
        return ("".join(dt).strip() or slug, None)

    def parse_page(self, url: str, raw_html: str) -> PageRecord | None:
        cls = self.classify(url, raw_html)
        doc = LH.fromstring(raw_html)
        book, slug = self.parse_url(url)
        slug = slug or ""
        root = self._content_root(doc)
        if root is None or not cls.keep_page:
            return None

        page_title, book_title = self._title(doc, slug)
        chapter = slug.split("-", 1)[0] if slug and slug[0].isdigit() else None
        section = None
        m = re.match(r"^(\d+)-(\d+)-", slug)
        if m:
            section = f"{m.group(1)}.{m.group(2)}"

        source = Source(
            site=self.site, book=book or "", book_title=book_title,
            chapter=chapter, section=section, page_slug=slug,
        )
        page_id = stable_id(url)
        return self._build_page_record(
            root, url, page_id, page_title, source, cls.content_type
        )

    def _build_page_record(
        self, root, url, page_id, page_title, source, content_type
    ) -> PageRecord:
        # The whole content body is kept as one markdown document: worked
        # examples, in-text notes, *and* practice problems all stay inline.
        # Problems aren't split out (no predictable structure to split on).
        body_tree = copy.deepcopy(root)
        image_urls = extract_image_urls(body_tree, url)
        body_text = to_markdown(body_tree, url)
        wc = _word_count(body_text)
        return PageRecord(
            id=page_id,
            url=url,
            title=page_title,
            body_text=body_text,
            source=source,
            content_type=content_type,
            char_count=len(body_text),
            word_count=wc,
            math_density=_math_density(body_text, wc),
            n_images=len(image_urls),
            image_urls=image_urls,
            content_hash=content_hash(body_text),
        )
