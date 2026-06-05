#!/usr/bin/env python3
"""Diagnostic probe: fetch ONE solutions-manual page, run extract_solution_blocks.

Usage:
    python scripts/probe_extract_solution_blocks.py
    python scripts/probe_extract_solution_blocks.py --url <solutions-page URL>

Point ``SOLUTIONS_URL`` (below) at a single OpenStax *solutions-manual* page —
e.g. a ``chapter-N`` answer-key page — then run this to see exactly what
``OpenStaxAdapter.extract_solution_blocks`` pulls out of it. For each solution
block it prints the label, the back-linked question slug/fragment, and the
Markdown answer (truncated). This isolates the answer-parsing step from the
full --get-qa pipeline (no LLM, no question-page fetching), so it's the place
to reproduce and debug failures like the ``to_markdown`` crash on comment nodes.

This hits the live OpenStax site exactly once and needs no Anthropic key.

Exit code: 0 if extraction ran (even with zero blocks), 1 on a fatal error.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

# Make the src package importable without installing.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import requests

from openstax_scraper.adapters.openstax import OpenStaxAdapter
from openstax_scraper.config import DEFAULT_USER_AGENT

# --- EDIT ME ----------------------------------------------------------------
# Hard-code the solutions-manual page you want to inspect. (Leave as a
# placeholder; paste a real ``.../books/<book>/pages/<solutions-slug>`` URL.)
SOLUTIONS_URL = "https://openstax.org/books/chemistry-2e/pages/chapter-1"
# ----------------------------------------------------------------------------

TIMEOUT = (5, 20)    # (connect, read)
ANSWER_PREVIEW = 600  # chars of answer Markdown to print per block


def _get(url: str) -> tuple[int, str]:
    session = requests.Session()
    session.headers.update(
        {"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "en"}
    )
    r = session.get(url, timeout=TIMEOUT)
    return r.status_code, r.text


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="probe_extract_solution_blocks",
        description="Probe extract_solution_blocks against one live solutions page.",
    )
    p.add_argument("--url", default=SOLUTIONS_URL,
                   help=f"Solutions-manual page URL (default: {SOLUTIONS_URL}).")
    p.add_argument("--full", action="store_true",
                   help="Print the full answer Markdown instead of a preview.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    url = args.url
    if "<book>" in url or "<solutions-page-slug>" in url:
        print("ERROR: set SOLUTIONS_URL in the script (or pass --url) to a real "
              "solutions-manual page first.")
        return 1

    print(f"Fetching: {url}")
    try:
        status, html = _get(url)
    except requests.RequestException as exc:
        print(f"ERROR: request failed: {exc}")
        return 1
    if status != 200:
        print(f"ERROR: HTTP {status}")
        return 1
    print(f"  OK ({len(html):,} bytes)\n")

    adapter = OpenStaxAdapter()
    try:
        blocks = adapter.extract_solution_blocks(url, html)
    except Exception:  # noqa: BLE001 — we WANT the full traceback while debugging
        print("ERROR: extract_solution_blocks raised:\n")
        traceback.print_exc()
        return 1

    print(f"extract_solution_blocks returned {len(blocks)} block(s):\n")
    for i, b in enumerate(blocks, 1):
        print(f"{'=' * 70}")
        print(f"[{i}/{len(blocks)}]  label={b.label!r}")
        print(f"        question_slug={b.question_slug!r}  fragment={b.fragment!r}")
        print(f"{'-' * 70}")
        answer = b.answer_md if args.full else b.answer_md[:ANSWER_PREVIEW]
        print(answer)
        if not args.full and len(b.answer_md) > ANSWER_PREVIEW:
            print(f"... [{len(b.answer_md) - ANSWER_PREVIEW} more chars]")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
