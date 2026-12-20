"""Readable-text extraction from HTML, using regular expressions only.

This runs inside a Worker request, where the free plan allows 10 ms of CPU. A
pure-Python HTML parser needs 20-30 ms for a typical 100-250 KB KHU page, while
the `re` engine is C (WebAssembly under Pyodide) and does the same job in a few
milliseconds. The cost is precision: nested elements of the same tag (a <nav>
inside a <nav>) are cut at the first closing tag. That is good enough for
reading page text; the careful, scored extraction is in crawl_pages.py.
"""

from __future__ import annotations

import html as _html
import re

# Elements whose whole content is never page text.
_DROP = re.compile(
    r"<!--.*?-->"
    r"|<(script|style|noscript|svg|template|iframe|nav|header|footer|aside|form)\b[^>]*>.*?</\1\s*>",
    re.S | re.I,
)

# Containers that hold the main content on KHU pages, best first.
_CONTENT = [
    re.compile(p, re.I)
    for p in (
        r"<article\b[^>]*\bclass=[\"'][^\"']*\bsub_contents\b",
        r"<div\b[^>]*\bclass=[\"'][^\"']*\bsub-page__content\b",
        r"<div\b[^>]*\bclass=[\"'][^\"']*\bsub_contents_wrap\b",
        r"<div\b[^>]*\bclass=[\"'][^\"']*\bmain-gallery\b",
        r"<div\b[^>]*\bclass=[\"'][^\"']*\bmain\b",
        r"<main\b",
    )
]

_BLOCK_TAG = re.compile(
    r"<(?:br|p|div|li|tr|td|th|h[1-6]|section|article|main|table|ul|ol|dd|dt|"
    r"blockquote|pre)\b[^>]*>|</(?:p|div|li|tr|td|th|h[1-6]|section|article|"
    r"main|table|ul|ol|dd|dt|blockquote|pre)\s*>",
    re.I,
)
_ANY_TAG = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"[ \t\r\f\v\xa0]+")
_LETTER = re.compile(r"[\uac00-\ud7a3a-zA-Z]")
_CSS_RULE = re.compile(r"^[.#:]?[a-zA-Z_-][a-zA-Z0-9_-]*\s*\{")


def _to_text(markup: str) -> str:
    text = _BLOCK_TAG.sub("\n", markup)
    text = _html.unescape(_ANY_TAG.sub("", text))
    text = _SPACES.sub(" ", text)
    out: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if len(s) <= 3 and not _LETTER.search(s):
            continue
        if _CSS_RULE.match(s):
            continue
        out.append(s)
    return "\n".join(out)


_CHUNK = 24_000


def _to_text_upto(markup: str, max_chars: int) -> str:
    """`_to_text`, but convert chunk by chunk and stop once `max_chars` is reached."""
    parts: list[str] = []
    size = 0
    start = 0
    while start < len(markup) and size <= max_chars:
        # Cut each chunk just before a tag, so no tag is split in two.
        end = markup.find("<", start + _CHUNK)
        end = len(markup) if end == -1 else end
        text = _to_text(markup[start:end])
        if text:
            parts.append(text)
            size += len(text) + 1
        start = end
    return "\n".join(parts)[:max_chars]


def extract_text(html: str, max_chars: int = 6000) -> str:
    """Return the cleaned main text of `html`, at most `max_chars` long."""
    body = _DROP.sub(" ", html)
    for pattern in _CONTENT:
        m = pattern.search(body)
        if m:
            # From the container to the end of the page: page chrome after it
            # (footers and the like) was already dropped above.
            text = _to_text_upto(body[m.start():], max_chars)
            if len(text) >= 40:
                return text
    return _to_text_upto(body, max_chars)


def decode_html(content: bytes, charset_hint: str | None = None) -> str:
    """Decode page bytes, honouring a <meta charset> (KHU pages use EUC-KR/CP949)."""
    codec = charset_hint or "utf-8"
    m = re.search(rb"<meta[^>]+charset=[\"']?([a-zA-Z0-9_\-]+)", content[:4096], re.I)
    if m:
        declared = m.group(1).decode("ascii", "ignore").lower()
        if declared in ("ks_c_5601-1987", "ksc5601", "euc-kr", "cp949", "ms949"):
            codec = "cp949"
        elif declared in ("iso-8859-1", "latin1", "latin-1"):
            codec = "latin-1"
        else:
            codec = declared
    try:
        return content.decode(codec, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")
