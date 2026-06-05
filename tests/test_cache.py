"""Mandatory on-disk cache with a refresh interval (TTL).

Entries are named ``<url-hash>-<epoch_seconds>.html``; a fresh entry is served
from disk, a stale one (older than ``page_refresh_interval``) forces a re-fetch,
and writing replaces any prior entry for the same URL.
"""

import hashlib
from pathlib import Path

from openstax_scraper.config import Config, default_cache_dir
from openstax_scraper.fetcher import Fetcher


class FakeResp:
    """Minimal requests.Response stand-in with a counter-tagged body."""

    def __init__(self, body: str, status: int = 200):
        self._body = body
        self.status_code = status
        self.headers = {"Content-Type": "text/html; charset=utf-8"}
        self.encoding = "utf-8"

    @property
    def apparent_encoding(self) -> str:
        return "utf-8"

    @property
    def text(self) -> str:
        return self._body


def _counting_fetcher(tmp_path, monkeypatch, **cfg_kwargs):
    """A Fetcher whose network 'GET' returns a fresh, counter-tagged body."""
    cfg = Config(cache_dir=tmp_path / "cache", delay=0.0, respect_robots=False,
                 **cfg_kwargs)
    fetcher = Fetcher(cfg)
    calls = {"n": 0}

    def fake_get(url, **kwargs):
        calls["n"] += 1
        return FakeResp(f"<html>{calls['n']}</html>")

    monkeypatch.setattr(fetcher.session, "get", fake_get)
    return fetcher, calls


def _digest(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()


URL = "https://openstax.org/books/calculus-volume-1/pages/1-introduction"


def test_default_cache_dir_is_independent_of_output_dir(monkeypatch):
    """The cache must not follow --output-dir, or changing it orphans the cache."""
    monkeypatch.delenv("OPENSTAX_CACHE_DIR", raising=False)
    cfg_a = Config(output_dir=Path("/tmp/out-a"))
    cfg_b = Config(output_dir=Path("/tmp/out-b"))
    # Same constant location regardless of where output goes...
    assert cfg_a.cache_dir == cfg_b.cache_dir == default_cache_dir()
    # ...and it does not live under either output dir.
    assert Path("/tmp/out-a") not in cfg_a.cache_dir.parents
    assert Path("/tmp/out-b") not in cfg_b.cache_dir.parents


def test_env_var_overrides_default_cache_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSTAX_CACHE_DIR", str(tmp_path / "pinned"))
    assert default_cache_dir() == tmp_path / "pinned"
    assert Config(output_dir=Path("/tmp/whatever")).cache_dir == tmp_path / "pinned"


def test_explicit_cache_dir_beats_env_var(tmp_path, monkeypatch):
    """An explicit cache_dir arg (used by callers/tests) wins over the env var."""
    monkeypatch.setenv("OPENSTAX_CACHE_DIR", str(tmp_path / "from-env"))
    cfg = Config(cache_dir=tmp_path / "explicit")
    assert cfg.cache_dir == tmp_path / "explicit"


def test_write_uses_hash_timestamp_filename(tmp_path, monkeypatch):
    fetcher, _ = _counting_fetcher(tmp_path, monkeypatch)
    fetcher._write_cache(URL, "<html>x</html>")
    files = list((tmp_path / "cache").glob("*.html"))
    assert len(files) == 1
    name = files[0].name
    assert name.startswith(_digest(URL) + "-")
    assert name.endswith(".html")
    # The trailing component parses as epoch seconds.
    assert int(name.split("-")[-1].split(".")[0]) > 0


def test_fresh_entry_is_served_from_cache(tmp_path, monkeypatch):
    fetcher, calls = _counting_fetcher(tmp_path, monkeypatch, page_refresh_interval=3600)
    first = fetcher.fetch(URL)
    assert first.ok and not first.from_cache and calls["n"] == 1

    second = fetcher.fetch(URL)
    assert second.ok and second.from_cache
    assert calls["n"] == 1            # no second network call
    assert second.html == first.html  # same cached bytes


def test_stale_entry_triggers_refetch(tmp_path, monkeypatch):
    fetcher, calls = _counting_fetcher(tmp_path, monkeypatch, page_refresh_interval=3600)
    fetcher.fetch(URL)
    assert calls["n"] == 1

    # Age the cached file well past the interval by rewriting its timestamp.
    cache = tmp_path / "cache"
    entry = next(cache.glob(f"{_digest(URL)}-*.html"))
    old_ts = int(entry.name.split("-")[-1].split(".")[0]) - 7200  # 2h ago
    entry.rename(cache / f"{_digest(URL)}-{old_ts}.html")

    refetched = fetcher.fetch(URL)
    assert refetched.ok and not refetched.from_cache
    assert calls["n"] == 2            # network hit again
    # Replace-on-write leaves exactly one (fresh) entry behind.
    assert len(list(cache.glob(f"{_digest(URL)}-*.html"))) == 1


def test_write_replaces_prior_entry(tmp_path, monkeypatch):
    fetcher, _ = _counting_fetcher(tmp_path, monkeypatch)
    cache = tmp_path / "cache"
    cache.mkdir(parents=True)
    # A pre-existing (older) entry for the same URL.
    (cache / f"{_digest(URL)}-1.html").write_text("old", encoding="utf-8")

    fetcher._write_cache(URL, "<html>new</html>")
    entries = list(cache.glob(f"{_digest(URL)}-*.html"))
    assert len(entries) == 1
    assert entries[0].read_text(encoding="utf-8") == "<html>new</html>"
