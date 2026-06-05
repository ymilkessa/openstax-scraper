"""Site-agnostic HTTP fetcher.

One implementation serves every site — all the per-site knowledge lives in the
adapters, never here. Responsibilities:

* **Retry/backoff** on transient failures (429/5xx) via ``urllib3``'s ``Retry``,
  honoring ``Retry-After``.
* **Politeness:** a configurable per-host delay (+jitter) between requests and a
  descriptive ``User-Agent``; ``robots.txt`` is parsed once per host and obeyed.
* **Mandatory on-disk cache** keyed by URL hash, so re-runs and tests don't
  re-hit the network. Each entry is named ``<url-hash>-<epoch_seconds>.html``;
  an entry older than ``config.page_refresh_interval`` is treated as a miss and
  the page is re-fetched (the stale file is replaced on write).
* **Error isolation:** every fetch returns a :class:`FetchResult`; network
  errors, timeouts, and 4xx/5xx are captured as ``error`` rather than raised, so
  one bad page never aborts a crawl.

The charset fix in :func:`decode_html` is shared with the CLI's single-page
path: OpenStax serves ``text/html`` with no charset, so ``requests`` would
otherwise decode the UTF-8 math as ISO-8859-1 mojibake.
"""

from __future__ import annotations

import hashlib
import logging
import random
import time
import urllib.robotparser as robotparser
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import Config

log = logging.getLogger(__name__)


def decode_html(resp: "requests.Response") -> str:
    """Decode a response body, recovering UTF-8 when the header omits a charset.

    ``requests`` defaults ``text/*`` without a declared charset to ISO-8859-1
    (RFC 2616). OpenStax does exactly that, which mangles math glyphs, so when
    no charset is advertised we trust the sniffed encoding (the document's
    ``<meta charset>`` / byte signature) instead.
    """
    if "charset" not in resp.headers.get("Content-Type", "").lower():
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


@dataclass
class FetchResult:
    url: str
    status: int | None = None
    html: str | None = None
    error: str | None = None
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and self.html is not None


class Fetcher:
    """Polite, resilient HTTP client driven by :class:`Config`."""

    def __init__(self, config: Config):
        self.cfg = config
        self.session = requests.Session()
        retry = Retry(
            total=config.retries,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET"],
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update(
            {"User-Agent": config.user_agent, "Accept-Language": "en"}
        )
        self._robots: dict[str, robotparser.RobotFileParser | None] = {}
        self._last_request: dict[str, float] = {}

    # ---- robots.txt --------------------------------------------------------
    def _can_fetch(self, url: str) -> bool:
        if not self.cfg.respect_robots:
            return True
        parts = urlparse(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            rp = robotparser.RobotFileParser()
            rp.set_url(host + "/robots.txt")
            try:
                rp.read()
            except Exception as exc:  # network/parse failure -> fail open, logged
                log.debug("robots.txt unreadable for %s: %s", host, exc)
                rp = None
            self._robots[host] = rp
        rp = self._robots[host]
        return True if rp is None else rp.can_fetch(self.cfg.user_agent, url)

    # ---- politeness --------------------------------------------------------
    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        last = self._last_request.get(host)
        if last is not None:
            jitter = self.cfg.jitter * self.cfg.delay
            target = max(0.0, self.cfg.delay + random.uniform(-jitter, jitter))
            elapsed = time.monotonic() - last
            if elapsed < target:
                time.sleep(target - elapsed)
        self._last_request[host] = time.monotonic()

    # ---- cache -------------------------------------------------------------
    # Entries are named "<digest>-<epoch_seconds>.html". The digest identifies
    # the URL; the timestamp encodes when it was fetched, so freshness can be
    # judged from the filename alone (no sidecar metadata).
    def _cache_digest(self, url: str) -> str:
        return hashlib.sha1(url.encode("utf-8")).hexdigest()

    @staticmethod
    def _timestamp_of(path) -> int | None:
        """Parse the epoch seconds out of a ``<digest>-<ts>.html`` filename."""
        try:
            return int(path.name.split("-")[-1].split(".")[0])
        except (ValueError, IndexError):
            return None

    def _read_cache(self, url: str) -> str | None:
        """Return cached HTML for ``url`` if a *fresh* entry exists, else None."""
        digest = self._cache_digest(url)
        try:
            matches = list(self.cfg.cache_dir.glob(f"{digest}-*.html"))
        except OSError:
            return None
        # Pick the newest entry (there should be one after a replace-on-write).
        newest, newest_ts = None, -1
        for path in matches:
            ts = self._timestamp_of(path)
            if ts is not None and ts > newest_ts:
                newest, newest_ts = path, ts
        if newest is None:
            return None
        if time.time() - newest_ts > self.cfg.page_refresh_interval:
            return None  # stale -> force a fresh fetch
        try:
            return newest.read_text(encoding="utf-8")
        except OSError:
            return None

    def _write_cache(self, url: str, html: str) -> None:
        digest = self._cache_digest(url)
        path = self.cfg.cache_dir / f"{digest}-{int(time.time())}.html"
        try:
            self.cfg.cache_dir.mkdir(parents=True, exist_ok=True)
            # Drop any prior entries for this URL so only the freshest remains.
            for old in self.cfg.cache_dir.glob(f"{digest}-*.html"):
                old.unlink()
            path.write_text(html, encoding="utf-8")
        except OSError as exc:  # cache is best-effort, never fatal (e.g. read-only dir)
            # Warn (not debug): a failed write means every re-run re-fetches this
            # page, which is exactly the silent degradation we want surfaced.
            log.warning(
                "could not cache %s to %s: %s (the page will be re-fetched next run)",
                url, self.cfg.cache_dir, exc,
            )

    # ---- fetch -------------------------------------------------------------
    def fetch(self, url: str) -> FetchResult:
        """Fetch ``url``, returning a :class:`FetchResult` (never raises)."""
        if not self._can_fetch(url):
            return FetchResult(url, error="disallowed by robots.txt")

        cached = self._read_cache(url)
        if cached is not None:
            return FetchResult(url, status=200, html=cached, from_cache=True)

        self._throttle(url)
        try:
            resp = self.session.get(
                url, timeout=(self.cfg.timeout_connect, self.cfg.timeout_read)
            )
        except requests.RequestException as exc:
            return FetchResult(url, error=str(exc))

        if resp.status_code >= 400:
            return FetchResult(url, status=resp.status_code, error=f"HTTP {resp.status_code}")

        html = decode_html(resp)
        self._write_cache(url, html)
        return FetchResult(url, status=resp.status_code, html=html)
