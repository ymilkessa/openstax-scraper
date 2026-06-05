"""Command-line entry point (``scrape_openstax``).

Two modes, one parse/emit path:

* ``--book-url`` — **crawl** a book: point at *any* page of the book; the
  URL is normalized to its ``/pages/preface`` page, the TOC is discovered from
  there, then every page is fetched/parsed/enriched. ``--chapters`` narrows the
  crawl to one or more chapters (e.g. ``--chapters=1`` or ``--chapters=1,2,3``);
  omit it to crawl the whole book.
* ``--from-file`` — parse a single saved page **offline** (no network), used by
  the tests and for quick inspection.

Adding ``--get-qa`` switches the ``--book-url`` crawl into a different mode: it
ignores ``--chapters`` and instead collects problem/solution pairs across the
whole book into ``questions_and_answers.jsonl`` (see :mod:`openstax_scraper.qa`).
It needs an Anthropic API key (the solutions-manual pages are discovered by a
cheap LLM); a book with no manuals yields an empty result.

The page modes enrich each page (language, reading time, keywords); all
modes validate against the JSON Schemas and write **idempotent** JSONL via
upsert-by-id, so re-running on an unchanged book is a no-op.

Examples
--------
    # Crawl selected chapters of a book (any in-book URL works as the seed)
    scrape_openstax --book-url=https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions \\
        --chapters=1,2,3 --output-dir=./out --validate

    # Crawl the whole book
    scrape_openstax --book-url=https://openstax.org/books/calculus-volume-1/pages/preface \\
        --output-dir=./out --validate

    # Collect problem/solution pairs for the whole book (needs ANTHROPIC_API_KEY)
    scrape_openstax --book-url=https://openstax.org/books/chemistry-2e/pages/preface \\
        --get-qa --output-dir=./out --validate

    # Parse a single saved fixture offline
    scrape_openstax --from-file tests/fixtures/calc1_1-1-review-of-functions.html \\
        --url https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import os
import sys
from collections import defaultdict
from pathlib import Path

from . import SCRAPER_VERSION
from .adapters.openstax import OpenStaxAdapter
from .config import DEFAULT_USER_AGENT, PAGE_REFRESH_INTERVAL, Config
from .crawler import CrawlResult, Crawler, CrawlStats
from .enrich import enrich_page
from .fetcher import Fetcher, decode_html
from .llm import AnthropicLLM, LLMError
from .qa import QACollector, QAResult
from .writers import upsert_jsonl, write_manifest

log = logging.getLogger("openstax_scraper")

# Exit codes (see the "Exit codes" section in the README):
#   0  ran to completion (per-page fetch/parse failures are tolerated)
#   2  fatal config/environment error that prevented the run
EXIT_OK = 0
EXIT_FATAL = 2


class _FatalError(Exception):
    """A configuration/environment problem that prevents the run from starting.

    Distinct from per-page failures, which the crawler isolates and counts but
    never propagates. A ``_FatalError`` is caught in :func:`main` and turned into
    a clean message + non-zero exit, instead of leaking a traceback.
    """


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch(url: str, user_agent: str) -> str:
    """Minimal one-shot fetch for the ``--from-file`` sibling / quick checks.

    Whole-book crawls use :class:`~openstax_scraper.fetcher.Fetcher`; this stays
    for the single-page path and the charset regression tests.
    """
    import requests

    resp = requests.get(
        url, headers={"User-Agent": user_agent, "Accept-Language": "en"},
        timeout=(5, 20),
    )
    resp.raise_for_status()
    return decode_html(resp)


def _parse_chapters(value: str) -> tuple[int, ...]:
    """Parse a comma-separated chapter list (``"1"`` or ``"1,2,3"``) to ints.

    Used as an argparse ``type``: a malformed entry raises
    ``ArgumentTypeError`` so the parser reports it cleanly. Duplicates are
    collapsed while preserving first-seen order.
    """
    chapters: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            n = int(part)
        except ValueError:
            raise argparse.ArgumentTypeError(
                f"--chapters expects comma-separated whole numbers, got {part!r}"
            ) from None
        if n not in chapters:
            chapters.append(n)
    return tuple(chapters)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scrape_openstax",
        description="OpenStax scraper: crawl a book into AI-ready JSONL.",
    )
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--book-url",
                     help="Any in-book OpenStax page URL "
                          "(/books/<book>/pages/...); crawls that book.")
    src.add_argument("--from-file", help="Local HTML file to parse (single page, offline).")
    p.add_argument("--url", help="Canonical URL when using --from-file.")
    p.add_argument(
        "--output-dir", type=Path,
        default=Path(os.environ.get("OPENSTAX_OUTPUT_DIR", "./out")),
        help="Where to write output (default ./out, or $OPENSTAX_OUTPUT_DIR if set).")
    p.add_argument("--chapters", type=_parse_chapters, default=(),
                   help="Restrict the crawl to one or more chapter numbers, "
                        "comma-separated with no spaces (e.g. 11 or 1,2,3). "
                        "Each keeps pages whose slug begins '<chapter>-'. "
                        "Omit to crawl the whole book.")
    p.add_argument("--delay", type=float, default=1.0,
                   help="Politeness delay in seconds between requests (default 1.0).")
    p.add_argument("--refresh-interval", type=float, default=PAGE_REFRESH_INTERVAL,
                   help="Seconds a cached page stays fresh before re-fetch "
                        f"(default {PAGE_REFRESH_INTERVAL}).")
    p.add_argument("--no-robots", action="store_true",
                   help="Do not consult robots.txt (default: obey it).")
    p.add_argument("--keywords", choices=["heuristic", "none"], default="heuristic",
                   help="Keyword extraction mode (default heuristic, offline).")
    p.add_argument("--include-types", default="",
                   help="Comma-separated content_types to keep (default: all).")
    p.add_argument("--get-qa", "--get_qa", dest="get_qa", action="store_true",
                   help="Collect problem/solution pairs into "
                        "questions_and_answers.jsonl instead of crawling pages. "
                        "Covers the whole book (ignores --chapters) and needs an "
                        "Anthropic API key (.env). No manuals -> empty result.")
    p.add_argument("--anthropic-api-key", "--anthropic_api_key",
                   dest="anthropic_api_key", default=None,
                   help="Anthropic API key for --get-qa. Takes precedence over "
                        "the ANTHROPIC_API_KEY environment variable; if omitted, "
                        "that variable is used as a fallback.")
    p.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    p.add_argument("--validate", action="store_true",
                   help="Validate records against schemas/ before writing.")
    p.add_argument("--dry-run", action="store_true",
                   help="Crawl, parse, validate — but write nothing.")
    p.add_argument("--log-level", default="INFO")
    return p


def _config_from_args(args) -> Config:
    include = tuple(t.strip() for t in args.include_types.split(",") if t.strip())
    return Config(
        book_url=args.book_url or "",
        output_dir=args.output_dir,
        chapters=args.chapters,
        delay=args.delay,
        user_agent=args.user_agent,
        respect_robots=not args.no_robots,
        page_refresh_interval=args.refresh_interval,
        keywords_mode=args.keywords,
        include_types=include,
        get_qa=args.get_qa,
        log_level=args.log_level,
        dry_run=args.dry_run,
    )


def _schema_dir() -> Path:
    """Locate the JSON Schemas, whether installed from a wheel or run from source.

    The schemas ship as package data inside ``openstax_scraper/schemas`` so a
    plain ``pip install`` works out of the box. ``$OPENSTAX_SCHEMA_DIR`` overrides
    that for ad-hoc use; ``./schemas`` is a last-resort fallback.
    """
    candidates = []
    env = os.environ.get("OPENSTAX_SCHEMA_DIR")
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(__file__).resolve().parent / "schemas",  # packaged data
        Path.cwd() / "schemas",
    ]
    for c in candidates:
        if (c / "page_record.schema.json").exists():
            return c
    raise FileNotFoundError(
        "Could not locate the JSON Schemas. Set OPENSTAX_SCHEMA_DIR to point at them."
    )


def _validate(records: list[dict], schema_name: str) -> None:
    import jsonschema

    schema = json.loads((_schema_dir() / schema_name).read_text(encoding="utf-8"))
    for i, rec in enumerate(records):
        try:
            jsonschema.validate(rec, schema)
        except jsonschema.ValidationError as exc:
            raise _FatalError(
                f"{schema_name}: record {rec.get('id', i)!r} is off-contract "
                f"at {'/'.join(map(str, exc.absolute_path)) or '<root>'}: {exc.message}"
            ) from exc


def _single_page(url: str, html: str, keywords_mode: str) -> CrawlResult:
    """Parse + enrich one already-loaded page into a CrawlResult."""
    adapter = OpenStaxAdapter()
    result = CrawlResult()
    page = adapter.parse_page(url, html)
    if page is not None:
        enrich_page(page, keywords_mode=keywords_mode)
        result.pages.append(page)
        result.stats.pages_kept = 1
    result.stats.fetched = 1
    result.stats.discovered = 1
    return result


def _emit(result: CrawlResult, cfg: Config, *, validate: bool, seed: str) -> None:
    """Validate (optional) + idempotently write records, grouped by book."""
    fetched_at = _now_iso()

    pages_by_book: dict[str, list[dict]] = defaultdict(list)
    for page in result.pages:
        page.fetched_at = fetched_at
        pages_by_book[page.source.book or "unknown"].append(page.to_dict())

    if validate:
        for recs in pages_by_book.values():
            _validate(recs, "page_record.schema.json")
        log.info("Records valid against JSON Schemas.")

    if cfg.dry_run:
        log.info("Dry run: %d page(s) validated, nothing written.",
                 result.stats.pages_kept)
        return

    for book in pages_by_book:
        book_dir = cfg.output_dir / book
        page_stats = upsert_jsonl(
            book_dir / "page_contents.jsonl", pages_by_book[book]
        )
        write_manifest(book_dir, {
            "seed_url": seed,
            "book": book,
            "scraper_version": SCRAPER_VERSION,
            "run_at": fetched_at,
            "pages": {"added": page_stats.added, "updated": page_stats.updated,
                      "unchanged": page_stats.unchanged, "total": page_stats.total},
            "stats": vars(result.stats),
        })
        log.info(
            "[%s] pages +%d ~%d =%d -> %s",
            book, page_stats.added, page_stats.updated, page_stats.unchanged,
            book_dir,
        )


def _build_result(args, cfg: Config) -> tuple[CrawlResult, str]:
    """Produce a :class:`CrawlResult` for either mode, or raise :class:`_FatalError`.

    Fatal preconditions (missing ``--from-file``, an unreachable seed) abort the
    run cleanly here; per-page failures inside the crawl are tolerated and only
    surface as ``stats.failed``.
    """
    if args.from_file:
        path = Path(args.from_file)
        if not path.exists():
            raise _FatalError(f"--from-file not found: {path}")
        url = args.url or f"file://{path.resolve()}"
        html = path.read_text(encoding="utf-8")
        return _single_page(url, html, cfg.keywords_mode), url

    seed = OpenStaxAdapter.seed_url(args.book_url)
    if seed is None:
        raise _FatalError(
            "--book-url must be an OpenStax book URL of the form "
            f"https://openstax.org/books/<book>/pages/...: {args.book_url!r}"
        )
    if cfg.chapters:
        log.info("Crawling chapter(s) %s from %s",
                 ", ".join(map(str, cfg.chapters)), seed)
    else:
        log.info("Crawling whole book from %s", seed)
    result = Crawler(OpenStaxAdapter(), Fetcher(cfg), cfg).run(seed)
    if result.stats.discovered == 0:
        # The frontier was never built -> the seed itself could not be fetched.
        # That's a precondition failure, not a per-page one, so it's fatal.
        raise _FatalError(f"could not fetch seed page: {seed}")
    return result, seed


def _run_qa(args, cfg: Config) -> tuple[QAResult, str]:
    """Collect Q&A pairs for a book, or raise :class:`_FatalError` on a bad start.

    Fatal preconditions: ``--get-qa`` without ``--book-url``, a missing API key
    / SDK, an unrecognizable book URL, or an unreachable seed. A book that simply
    has no solutions manuals is *not* fatal — it yields an empty result.
    """
    if args.from_file:
        raise _FatalError("--get-qa works with --book-url, not --from-file.")
    seed = OpenStaxAdapter.seed_url(args.book_url)
    if seed is None:
        raise _FatalError(
            "--book-url must be an OpenStax book URL of the form "
            f"https://openstax.org/books/<book>/pages/...: {args.book_url!r}"
        )
    try:
        llm = AnthropicLLM(api_key=args.anthropic_api_key)
    except LLMError as exc:
        raise _FatalError(str(exc)) from exc
    if cfg.chapters:
        log.info("--get-qa ignores --chapters; collecting all available Q&A pairs.")
    fetcher = Fetcher(cfg)
    seed_res = fetcher.fetch(seed)
    if not seed_res.ok:
        raise _FatalError(f"could not fetch seed page: {seed}")
    log.info("Discovering solutions manuals from %s", seed)
    result = QACollector(OpenStaxAdapter(), fetcher, llm).run(seed, seed_res.html)
    return result, seed


def _emit_qa(result: QAResult, cfg: Config, *, validate: bool, seed: str) -> None:
    """Validate (optional) + idempotently write Q&A records, grouped by book."""
    fetched_at = _now_iso()
    qa_by_book: dict[str, list[dict]] = defaultdict(list)
    for qa in result.pairs:
        qa.fetched_at = fetched_at
        qa_by_book[qa.source.book or "unknown"].append(qa.to_dict())

    if validate:
        for recs in qa_by_book.values():
            _validate(recs, "qa_record.schema.json")
        log.info("Q&A records valid against JSON Schemas.")

    if cfg.dry_run:
        log.info("Dry run: %d Q&A pair(s) validated, nothing written.",
                 result.stats.pairs)
        return

    for book, recs in qa_by_book.items():
        book_dir = cfg.output_dir / book
        stats = upsert_jsonl(book_dir / "questions_and_answers.jsonl", recs)
        write_manifest(book_dir, {
            "seed_url": seed,
            "book": book,
            "mode": "get-qa",
            "scraper_version": SCRAPER_VERSION,
            "run_at": fetched_at,
            "qa_pairs": {"added": stats.added, "updated": stats.updated,
                         "unchanged": stats.unchanged, "total": stats.total},
            "stats": vars(result.stats),
        })
        log.info("[%s] Q&A +%d ~%d =%d -> %s",
                 book, stats.added, stats.updated, stats.unchanged, book_dir)
    if not qa_by_book:
        log.info("No Q&A pairs collected; nothing written.")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s %(name)s: %(message)s",
    )
    cfg = _config_from_args(args)

    try:
        if cfg.get_qa:
            qa_result, seed = _run_qa(args, cfg)
            _emit_qa(qa_result, cfg, validate=args.validate, seed=seed)
            q = qa_result.stats
            log.info(
                "Summary: solution_pages=%d pairs=%d unresolved=%d dup=%d "
                "failed_pages=%d",
                q.solution_pages, q.pairs, q.unresolved, q.duplicates,
                q.failed_pages,
            )
            return EXIT_OK

        result, seed = _build_result(args, cfg)
        _emit(result, cfg, validate=args.validate, seed=seed)
    except _FatalError as exc:
        log.error("%s", exc)
        return EXIT_FATAL
    except FileNotFoundError as exc:  # e.g. schemas/ not locatable under --validate
        log.error("%s", exc)
        return EXIT_FATAL

    s: CrawlStats = result.stats
    log.info(
        "Summary: discovered=%d fetched=%d kept=%d skipped=%d failed=%d dup=%d",
        s.discovered, s.fetched, s.pages_kept, s.skipped, s.failed,
        s.duplicates,
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
