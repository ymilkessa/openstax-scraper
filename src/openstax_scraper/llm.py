"""Thin Anthropic wrapper for the LLM-backed solutions-manual discovery.

The only place the scraper calls a language model is :meth:`OpenStaxAdapter.
discover_solutions_pages` (under ``--get-qa``): solutions manuals show up under
wildly different names/positions across books, so a cheap model reads the TOC
and points at the right pages. Everything downstream of that (the actual
problem<->solution pairing) is deterministic HTML parsing.

This module is intentionally tiny and dependency-light:

* ``anthropic`` is imported lazily, with a clear error if the extra is missing.
* The API key is read from the environment, with a best-effort ``.env`` loader
  so a local ``.env`` just works.
* :class:`AnthropicLLM` exposes a single ``complete(system, user) -> str`` method
  so callers (and tests, via a fake) depend on a one-method interface, not on
  the Anthropic SDK shape.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

# Default to the cheapest current Claude; override with OPENSTAX_LLM_MODEL.
DEFAULT_MODEL = "claude-haiku-4-5"


class LLMError(RuntimeError):
    """A configuration/runtime problem with the LLM (missing key, SDK, API error)."""


def load_dotenv(path: str | os.PathLike[str] = ".env") -> None:
    """Populate ``os.environ`` from a ``.env`` file if present (no overrides).

    Deliberately minimal (``KEY=VALUE`` per line, ``#`` comments, optional
    surrounding quotes) to avoid a hard dependency on ``python-dotenv``. Existing
    environment variables always win, so an explicitly-exported key is never
    clobbered. Missing/unreadable files are silently ignored.
    """
    p = Path(path)
    if not p.is_file():
        return
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        log.debug(".env unreadable (%s): %s", p, exc)
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


class AnthropicLLM:
    """Minimal Anthropic Messages client exposing ``complete(system, user)``."""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        load_dotenv()
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise LLMError(
                "ANTHROPIC_API_KEY is not set. Add it to a .env file in the "
                "working directory (or export it) to use --get-qa."
            )
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise LLMError(
                "The 'anthropic' package is required for --get-qa. "
                "Install it with: pip install 'openstax-scraper[llm]'."
            ) from exc
        self._client = anthropic.Anthropic(api_key=key)
        self.model = model or os.environ.get("OPENSTAX_LLM_MODEL") or DEFAULT_MODEL
        self.max_tokens = max_tokens

    def complete(self, *, system: str, user: str) -> str:
        """Return the model's text reply to a single user message."""
        try:
            msg = self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except Exception as exc:  # SDK raises a family of errors; treat uniformly
            raise LLMError(f"Anthropic API call failed: {exc}") from exc
        return "".join(
            block.text for block in msg.content
            if getattr(block, "type", None) == "text"
        )
