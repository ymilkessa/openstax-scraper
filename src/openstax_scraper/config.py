"""Runtime configuration for the scraper.

A single immutable dataclass carries every tunable so the fetcher, crawler, and
CLI share one source of truth. Defaults are conservative and polite.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_cache_dir

from . import __version__

APP_NAME = "openstax-scraper"

DEFAULT_USER_AGENT = (
    f"krew-edtech-research-crawler/{__version__} "
    "(+mailto:yoftahemilkessa@gmail.com)"
)

# A cached page older than this many seconds is considered stale and re-fetched.
# OpenStax textbook content is near-static, so the default is generous (5 days);
# override per-run with ``--refresh-interval``.
PAGE_REFRESH_INTERVAL = 5 * 24 * 60 * 60


def default_cache_dir() -> Path:
    """The constant, OS-appropriate directory for the HTTP page cache.

    Deliberately **independent of ``--output-dir``**: the cache is a private
    speed/politeness optimization, not output, so it lives in one stable place
    and is reused across runs no matter where parsed JSONL is written (changing
    the output dir used to silently orphan the cache). Resolution order:

    1. ``$OPENSTAX_CACHE_DIR`` if set — an explicit override (handy for pinning
       the cache in tests/CI or onto a specific volume).
    2. otherwise the per-user cache dir for this app, via ``platformdirs``:
       ``~/.cache/openstax-scraper`` on Linux (honoring ``$XDG_CACHE_HOME``),
       ``~/Library/Caches/openstax-scraper`` on macOS, and the local
       ``%LOCALAPPDATA%`` cache on Windows.
    """
    env = os.environ.get("OPENSTAX_CACHE_DIR")
    if env:
        return Path(env)
    return Path(user_cache_dir(APP_NAME))


@dataclass(frozen=True)
class Config:
    """Crawl/fetch/output settings shared across components."""

    # Any in-book OpenStax page URL (``/books/<book>/pages/...``); the CLI
    # normalizes it to the book's ``/pages/preface`` page, whose preloaded TOC
    # seeds discovery for the whole book.
    book_url: str = ""
    output_dir: Path = Path("./out")

    # Crawl limits. ``chapters`` (when non-empty) restricts the frontier to those
    # chapters' pages — those whose final slug begins ``<chapter>-`` for any
    # listed chapter (e.g. ``(11,)`` keeps all ``11-...`` pages; ``(1, 2)`` keeps
    # ``1-...`` and ``2-...``). An empty tuple means crawl the whole book.
    # ``max_pages`` is not a user knob; it's an internal safety ceiling on the
    # frontier so a runaway TOC can never fan out without bound.
    chapters: tuple[int, ...] = field(default_factory=tuple)
    max_pages: int = 10_000
    max_depth: int = 50  # only used by the link-following fallback

    # When set, switch off the default page crawl and instead collect
    # problem<->solution pairs across the *whole* book (``chapters`` is ignored).
    # Requires an Anthropic API key (the solutions-manual pages are discovered by
    # a cheap LLM reading the TOC). See :mod:`openstax_scraper.qa`.
    get_qa: bool = False

    # Politeness / fetching
    delay: float = 1.0  # seconds between requests to the same host
    jitter: float = 0.3  # +/- random fraction of delay
    timeout_connect: float = 5.0
    timeout_read: float = 20.0
    retries: int = 3
    user_agent: str = DEFAULT_USER_AGENT
    respect_robots: bool = True
    # Caching is mandatory; freshness is governed by the refresh interval, not an
    # on/off switch. A cache entry older than ``page_refresh_interval`` seconds is
    # treated as a miss and the page is re-fetched.
    #
    # The cache lives in a constant, OS-appropriate location (see
    # :func:`default_cache_dir`) that is **independent of ``--output-dir``**, so
    # changing where output is written no longer orphans previously cached pages.
    # Pass an explicit ``cache_dir`` to override (the tests do this).
    cache_dir: Path | None = None
    page_refresh_interval: float = PAGE_REFRESH_INTERVAL

    # Enrichment
    keywords_mode: str = "heuristic"  # heuristic | llm | none
    include_types: tuple[str, ...] = field(default_factory=tuple)  # empty => all kept

    log_level: str = "INFO"
    dry_run: bool = False

    def __post_init__(self) -> None:
        # Default the cache to a constant per-user (or $OPENSTAX_CACHE_DIR)
        # location, decoupled from ``output_dir``. Done here (not as a field
        # default) so the env var is read at construction time;
        # ``object.__setattr__`` is required since we're frozen.
        if self.cache_dir is None:
            object.__setattr__(self, "cache_dir", default_cache_dir())
