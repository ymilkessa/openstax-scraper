"""Regression tests for HTTP response decoding in cli._fetch.

OpenStax serves ``Content-Type: text/html`` with *no* charset, which makes
``requests`` fall back to its RFC-2616 ISO-8859-1 default and mangle the UTF-8
math (e.g. "≤" -> "â\\x89¤"). The offline fixtures are already-clean UTF-8, so
this failure mode is invisible to the parser tests — it must be tested at the
fetch boundary directly.
"""

import requests

from openstax_scraper.cli import _fetch
from openstax_scraper.config import Config
from openstax_scraper.fetcher import Fetcher


class _FakeResp:
    """Minimal stand-in mimicking requests' lazy text decoding."""

    def __init__(self, body: bytes, content_type: str):
        self.content = body
        self.headers = {"Content-Type": content_type}
        # requests sets this from the header; ISO-8859-1 when text/* lacks charset.
        self.encoding = "ISO-8859-1" if "charset" not in content_type else "utf-8"

    def raise_for_status(self):
        return None

    @property
    def apparent_encoding(self) -> str:
        # Stands in for charset_normalizer/chardet sniffing the bytes.
        return "utf-8"

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")


def _patch(monkeypatch, body: bytes, content_type: str):
    monkeypatch.setattr(
        requests, "get", lambda *a, **k: _FakeResp(body, content_type)
    )


def test_fetch_recovers_utf8_when_header_lacks_charset(monkeypatch):
    html = '<html><body><math><mo>≤</mo><mi>∞</mi></math></body></html>'
    _patch(monkeypatch, html.encode("utf-8"), "text/html")
    out = _fetch("https://example.test/x", "ua")
    assert "≤" in out and "∞" in out
    assert "â" not in out  # no mojibake survived


def test_fetch_honors_explicit_header_charset(monkeypatch):
    html = "<html><body>café ≤</body></html>"
    _patch(monkeypatch, html.encode("utf-8"), "text/html; charset=utf-8")
    out = _fetch("https://example.test/x", "ua")
    assert "café" in out and "≤" in out


def test_cache_write_is_best_effort_when_dir_unwritable(tmp_path):
    """An uncreatable cache dir must not crash the run (e.g. read-only CWD in Docker).

    Point the cache at a path *under a regular file*, so mkdir raises an OSError
    (NotADirectoryError) — the same failure class as the Docker PermissionError.
    """
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    cfg = Config(cache_dir=blocker / "cache", respect_robots=False)
    fetcher = Fetcher(cfg)
    # Must return without raising; the cache simply isn't written.
    fetcher._write_cache("https://example.test/x", "<html>body</html>")


def test_failed_cache_write_logs_a_warning(tmp_path, caplog):
    """A failed persist must surface as a WARNING, not vanish silently."""
    import logging

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    cfg = Config(cache_dir=blocker / "cache", respect_robots=False)
    fetcher = Fetcher(cfg)
    with caplog.at_level(logging.WARNING, logger="openstax_scraper.fetcher"):
        fetcher._write_cache("https://example.test/x", "<html>body</html>")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "https://example.test/x" in warnings[0].getMessage()
