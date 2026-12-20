"""Readable-text extraction from HTML with the standard library only.

A single pass of `html.parser`: it collects the text of the whole body and of
the first content container that the KHU sites use (see `_CONTENT`), skipping
scripts, navigation and other page chrome. This is deliberately cheaper than
the scoring done by crawl_pages.py, because it runs inside a Worker request
with a small CPU budget.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

# Elements whose text is never content.
_SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside",
         "iframe", "form", "svg", "template"}

# Containers that hold the main content on KHU pages, best first: (tag, class).
_CONTENT = [
    ("article", "sub_contents"),
    ("div", "sub-page__content"),
    ("div", "sub_contents_wrap"),
    ("div", "main-gallery"),
    ("div", "main"),
    ("main", None),
]

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
         "meta", "param", "source", "track", "wbr"}

_BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5",
          "h6", "section", "article", "main", "table", "ul", "ol", "dd", "dt",
          "blockquote", "pre"}


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.skip_depth = 0
        self.body: list[str] = []
        # Text per content selector, while that container is open.
        self.found: dict[int, list[str]] = {}
        self.open: dict[int, int] = {}  # selector index -> stack depth

    def _match(self, tag: str, attrs) -> int | None:
        classes = None
        for i, (t, cls) in enumerate(_CONTENT):
            if t != tag or i in self.found:
                continue
            if cls is None:
                return i
            if classes is None:
                classes = set((dict(attrs).get("class") or "").split())
            if cls in classes:
                return i
        return None

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag == "br":
                self._text("\n")
            return
        self.stack.append(tag)
        if self.skip_depth or tag in _SKIP:
            self.skip_depth += 1
            return
        i = self._match(tag, attrs)
        if i is not None:
            self.found[i] = []
            self.open[i] = len(self.stack)
        if tag in _BLOCK:
            self._text("\n")

    def handle_endtag(self, tag):
        if tag in _VOID or tag not in self.stack:
            return
        # Close up to the matching tag (tolerates unclosed children).
        while self.stack:
            depth = len(self.stack)
            top = self.stack.pop()
            if self.skip_depth:
                self.skip_depth -= 1
            for i, d in list(self.open.items()):
                if d == depth:
                    del self.open[i]
            if top == tag:
                break
        if tag in _BLOCK:
            self._text("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self._text(data)

    def _text(self, s: str) -> None:
        self.body.append(s)
        for i in self.open:
            self.found[i].append(s)


def _clean(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v\xa0]+", " ", text)
    out: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        letters = len(re.findall(r"[\uac00-\ud7a3a-zA-Z]", s))
        if letters == 0 and len(s) <= 3:
            continue
        if re.match(r"^[.#:]?[a-zA-Z_-][a-zA-Z0-9_-]*\s*\{", s):
            continue
        out.append(s)
    return "\n".join(out)


def extract_text(html: str, max_chars: int = 6000) -> str:
    """Return the cleaned main text of `html`, at most `max_chars` long."""
    p = _Extractor()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001 - malformed HTML: use what was parsed
        pass
    for i in range(len(_CONTENT)):
        if i in p.found:
            text = _clean("".join(p.found[i]))
            if len(text) >= 40:
                return text[:max_chars]
    return _clean("".join(p.body))[:max_chars]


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
