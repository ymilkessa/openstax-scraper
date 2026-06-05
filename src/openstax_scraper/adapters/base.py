"""Site-adapter interface.

A ``SiteAdapter`` isolates *all* site-specific knowledge (how to enumerate
pages, classify a page, and parse it into records) behind a stable interface so
the generic crawler/enricher never imports OpenStax specifics. Supporting a new
site = adding one adapter. Fetching stays site-agnostic (see ``fetcher.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..models import PageRecord


@dataclass(frozen=True)
class PageClass:
    """Classification result driving routing."""

    content_type: str
    keep_page: bool          # emit a PageRecord?


@runtime_checkable
class SiteAdapter(Protocol):
    site: str
    domain: str

    def discover_pages(self, seed_url: str, raw_html: str) -> list[str]:
        """Ordered, deduplicated list of content-page URLs for the book."""
        ...

    def is_internal(self, url: str) -> bool:
        """Is ``url`` in-scope for this crawl (same host + same book)?"""
        ...

    def classify(self, url: str, raw_html: str) -> PageClass:
        """Decide content_type and whether to keep the page."""
        ...

    def parse_page(self, url: str, raw_html: str) -> PageRecord | None:
        """Parse a page into a PageRecord (or None if it has no content body)."""
        ...
