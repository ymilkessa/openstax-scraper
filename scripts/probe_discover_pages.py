#!/usr/bin/env python3
"""Diagnostic probe: fetch a seed page, run discover_pages, then verify each URL.

Usage:
    python scripts/probe_discover_pages.py
    python scripts/probe_discover_pages.py --url <any OpenStax book page URL>

Hits the live OpenStax site. Waits 2 s between requests. Prints a summary
of which URLs are reachable and which return the 404-style error page, so
we can identify routes that discover_pages incorrectly includes.

The default seed is Calculus Volume 1; pass ``--url`` to probe a different
book (e.g. Algebra and Trigonometry) and confirm discovery generalizes.

Exit code: 0 if all URLs are reachable, 1 if any are broken.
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

DEFAULT_SEED = "https://openstax.org/books/calculus-volume-1/pages/1-1-review-of-functions"
DELAY = 2.0          # seconds between requests
TIMEOUT = (5, 20)    # (connect, read)
NOT_FOUND_MARKER = "Uh oh, we can't find the page you requested."


def _get(session: requests.Session, url: str) -> tuple[int, str]:
    """Return (status_code, body_text). Captures exceptions as status -1."""
    try:
        r = session.get(url, timeout=TIMEOUT)
        return r.status_code, r.text
    except requests.RequestException as exc:
        return -1, str(exc)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="probe_discover_pages",
        description="Probe discover_pages against a live OpenStax book.",
    )
    p.add_argument(
        "--url",
        default=DEFAULT_SEED,
        help="Seed page URL of the book to probe "
             f"(default: {DEFAULT_SEED}).",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    seed = args.url

    adapter = OpenStaxAdapter()
    session = requests.Session()
    session.headers.update({
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept-Language": "en",
    })

    # --- Step 1: fetch the seed page ---
    print(f"Fetching seed: {seed}")
    status, seed_html = _get(session, seed)
    if status != 200:
        print(f"  ERROR: seed returned HTTP {status}")
        return 1
    print(f"  OK ({len(seed_html):,} bytes)\n")

    # --- Step 2: discover pages ---
    urls = adapter.discover_pages(seed, seed_html)
    print(f"discover_pages returned {len(urls)} URL(s):\n")

    # --- Step 3: probe each URL ---
    ok: list[str] = []
    broken: list[tuple[str, str]] = []   # (url, reason)

    for i, url in enumerate(urls, 1):
        time.sleep(DELAY)
        status, body = _get(session, url)

        if status == -1:
            reason = f"REQUEST ERROR: {body}"
            broken.append((url, reason))
            icon = "✗ ERR"
        elif status >= 400:
            reason = f"HTTP {status}"
            broken.append((url, reason))
            icon = f"✗ {status}"
        elif NOT_FOUND_MARKER in body:
            reason = "404-content (page shows 'Uh oh…' despite HTTP 200)"
            broken.append((url, reason))
            icon = "✗ 404-body"
        else:
            ok.append(url)
            icon = "✓"

        slug = url.rsplit("/", 1)[-1]
        print(f"  [{i:>3}/{len(urls)}] {icon}  {slug}")

    # --- Summary ---
    print(f"\n{'='*60}")
    print(f"Total discovered : {len(urls)}")
    print(f"Reachable        : {len(ok)}")
    print(f"Broken           : {len(broken)}")

    if broken:
        print("\nBroken URLs:")
        for url, reason in broken:
            slug = url.rsplit("/", 1)[-1]
            print(f"  {reason:<35}  {slug}")
        return 1

    print("\nAll discovered URLs are reachable.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
