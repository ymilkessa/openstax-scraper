#!/usr/bin/env python3
"""Diagnostic probe: fetch a seed page, run discover_solutions_pages via the LLM.

Usage:
    python scripts/probe_discover_solutions.py
    python scripts/probe_discover_solutions.py --url <any OpenStax book page URL>

Hits the live OpenStax site once (to grab the TOC) and calls the Anthropic API
once (to identify the solutions-manual pages), then probes each discovered URL
to confirm it is reachable. Use it to check that solutions-page discovery is
robust across different books — the manuals show up under inconsistent names,
so this is the spot to eyeball the model's picks before a full --get-qa run.

Requires an Anthropic API key: put ``ANTHROPIC_API_KEY=...`` in a local ``.env``
(or export it). Override the model with ``OPENSTAX_LLM_MODEL``.

Exit code: 0 if discovery ran (even with zero results), 1 on a fatal error.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Make the src package importable without installing.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import requests

from openstax_scraper.adapters.openstax import OpenStaxAdapter
from openstax_scraper.config import DEFAULT_USER_AGENT
from openstax_scraper.llm import AnthropicLLM, LLMError

# Chemistry 2e is a good default: it ships a per-chapter answer key (the
# ``chapter-N`` solution pages from the prompt examples).
DEFAULT_SEED = "https://openstax.org/books/chemistry-2e/pages/preface"
DELAY = 2.0          # seconds between requests
TIMEOUT = (5, 20)    # (connect, read)
NOT_FOUND_MARKER = "Uh oh, we can't find the page you requested."


def _get(session: requests.Session, url: str) -> tuple[int, str]:
    try:
        r = session.get(url, timeout=TIMEOUT)
        return r.status_code, r.text
    except requests.RequestException as exc:
        return -1, str(exc)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="probe_discover_solutions",
        description="Probe discover_solutions_pages against a live OpenStax book.",
    )
    p.add_argument("--url", default=DEFAULT_SEED,
                   help=f"Any in-book page URL to seed from (default: {DEFAULT_SEED}).")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    adapter = OpenStaxAdapter()
    seed = adapter.seed_url(args.url) or args.url

    try:
        llm = AnthropicLLM()
    except LLMError as exc:
        print(f"ERROR: {exc}")
        return 1
    print(f"Using model: {llm.model}")

    session = requests.Session()
    session.headers.update(
        {"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "en"}
    )

    print(f"Fetching seed: {seed}")
    status, seed_html = _get(session, seed)
    if status != 200:
        print(f"  ERROR: seed returned HTTP {status}")
        return 1
    print(f"  OK ({len(seed_html):,} bytes)\n")

    try:
        urls = adapter.discover_solutions_pages(seed, seed_html, llm=llm)
    except LLMError as exc:
        print(f"ERROR: LLM discovery failed: {exc}")
        return 1

    print(f"discover_solutions_pages returned {len(urls)} URL(s):\n")
    if not urls:
        print("  (none — this book may have no solutions manual)")
        return 0

    ok, broken = 0, []
    for i, url in enumerate(urls, 1):
        time.sleep(DELAY)
        status, body = _get(session, url)
        slug = url.rsplit("/", 1)[-1]
        if status == 200 and NOT_FOUND_MARKER not in body:
            ok += 1
            icon = "✓"
        else:
            reason = f"HTTP {status}" if status != 200 else "404-body"
            broken.append((slug, reason))
            icon = f"✗ {reason}"
        print(f"  [{i:>3}/{len(urls)}] {icon}  {slug}")

    print(f"\n{'=' * 60}")
    print(f"Discovered : {len(urls)}")
    print(f"Reachable  : {ok}")
    print(f"Broken     : {len(broken)}")
    for slug, reason in broken:
        print(f"  {reason:<12}  {slug}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
