"""Locate and load LLM prompt templates.

Prompts are Markdown files (not baked into Python) so they can be iterated on
without code changes. They ship as package data inside
``openstax_scraper/prompts`` so a plain ``pip install`` finds them. The lookup
mirrors :func:`openstax_scraper.cli._schema_dir`: an explicit
``OPENSTAX_PROMPT_DIR`` wins, then the packaged directory, then ``./prompts``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path


def prompt_dir() -> Path:
    candidates: list[Path] = []
    env = os.environ.get("OPENSTAX_PROMPT_DIR")
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(__file__).resolve().parent / "prompts",  # packaged data
        Path.cwd() / "prompts",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    raise FileNotFoundError(
        "Could not locate the prompt templates. Set OPENSTAX_PROMPT_DIR to point at them."
    )


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    """Return the text of ``prompts/<name>`` (cached)."""
    return (prompt_dir() / name).read_text(encoding="utf-8")
