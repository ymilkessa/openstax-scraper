"""Math-aware HTML -> Markdown conversion.

Converts a cleaned lxml content subtree to Markdown while preserving math as
LaTeX. The tricky part is that ``markdownify`` escapes Markdown metacharacters
(``_``, ``*``, ``\\``) in text — which would corrupt LaTeX like ``x_{1}``. So we:

1. Rewrite ``<img src>`` to absolute URLs and collect them.
2. Replace every ``<math>`` element with an inert alphanumeric **sentinel**
   token (which Markdown never escapes), remembering its LaTeX.
3. Serialize + ``markdownify`` the HTML.
4. Substitute the sentinels back with the real ``$...$`` / ``$$...$$`` LaTeX.
5. Normalize whitespace.

This keeps LaTeX byte-for-byte intact through the Markdown pass.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from lxml import etree
from markdownify import markdownify as _markdownify

from .mathml import convert_math_element

_SENTINEL = "zZmathZz{i}zZendZz"  # pure alnum -> never escaped by markdownify
_SENTINEL_RE = re.compile(r"zZmathZz(\d+)zZendZz")


def _ln(el) -> str:
    # Comment / ProcessingInstruction / Entity nodes carry a non-string ``tag``
    # (a callable like ``etree.Comment``), which would blow up ``QName``. They
    # have no localname, so report ``""`` and let element checks skip them.
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return etree.QName(tag).localname


def _replace_with_text(el, text: str) -> None:
    """Replace an element with a text string, preserving document order."""
    prev = el.getprevious()
    parent = el.getparent()
    tail = el.tail or ""
    if parent is None:
        return
    if prev is not None:
        prev.tail = (prev.tail or "") + text + tail
    else:
        parent.text = (parent.text or "") + text + tail
    parent.remove(el)


def extract_image_urls(subtree, base_url: str) -> list[str]:
    """Absolute image URLs referenced in the subtree (order-preserving, unique)."""
    seen: list[str] = []
    for img in subtree.iter():
        if _ln(img) != "img":
            continue
        src = img.get("src")
        if not src:
            continue
        absolute = urljoin(base_url, src)
        if absolute not in seen:
            seen.append(absolute)
    return seen


def to_markdown(subtree, base_url: str) -> str:
    """Convert a content subtree to clean Markdown with LaTeX math preserved.

    The subtree is mutated, so callers should pass a deep copy.
    """
    # 1. Make image srcs absolute so markdownify emits usable links.
    for img in subtree.iter():
        if _ln(img) == "img" and img.get("src"):
            img.set("src", urljoin(base_url, img.get("src")))

    # 2. Swap math nodes for sentinels.
    latex_by_index: list[str] = []
    for math in [n for n in subtree.iter() if _ln(n) == "math"]:
        idx = len(latex_by_index)
        latex_by_index.append(convert_math_element(math))
        _replace_with_text(math, _SENTINEL.format(i=idx))

    # 3. Serialize + convert.
    html = etree.tostring(subtree, encoding="unicode", method="html")
    md = _markdownify(html, heading_style="ATX", bullets="-")

    # 4. Restore LaTeX.
    md = _SENTINEL_RE.sub(lambda m: latex_by_index[int(m.group(1))], md)

    # 5. Normalize whitespace.
    return normalize_whitespace(md)


def normalize_whitespace(text: str) -> str:
    text = text.replace(" ", " ")  # non-breaking spaces
    lines = [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.splitlines()]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)  # at most one blank line between blocks
    return out.strip()
