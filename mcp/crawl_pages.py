# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "httpx",
#   "selectolax",
# ]
# ///

"""Crawl every department's homepage intro and curriculum pages into src/pages.json.

The MCP server runs on Cloudflare Workers, where fetching and parsing these
sites on every request would not fit the CPU limit (and a Worker cannot skip
certificate checks, which some department sites need). So this script does the
scraping ahead of time, the same way scripts/crawl-lectures.ts does for the
timetable, and `get_department` / `get_curriculum` serve the saved copy.

    uv run mcp/crawl_pages.py              # all departments
    uv run mcp/crawl_pages.py 수학과 물리학과  # just these (merged into the file)

Then redeploy the Worker (`pnpm deploy:mcp`) to publish the new data.
"""

from __future__ import annotations

import json
import re
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from selectolax.lexbor import LexborHTMLParser

SRC = Path(__file__).resolve().parent / "src"
COLLEGES_PATH = SRC / "colleges.json"
PAGES_PATH = SRC / "pages.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ko,en;q=0.8",
}


# ---------------------------------------------------------------------------
# Web scraping (charset detection, content extraction, sub-page discovery).
# This is the genuinely reusable part — it is URL-agnostic, not KHU-specific.
# ---------------------------------------------------------------------------

_STRIP_SELECTOR = "script, style, noscript, nav, header, footer, aside, iframe, form"

_CONTENT_SELECTORS = [
    'article.sub_contents',
    'div.sub-page__content',
    'div.sub_contents_wrap',
    'div.main-gallery',
    'div.main',
    'main',
]


def _node_text(node, max_len: int = 20000) -> str:
    for junk in node.css(_STRIP_SELECTOR):
        junk.decompose()
    text = node.text(separator="\n", strip=True)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return _drop_artifact_lines(text).strip()[:max_len]


def _drop_artifact_lines(text: str) -> str:
    out: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        letters = len(re.findall(r"[\uac00-\ud7a3a-zA-Z]", s))
        if letters == 0 and len(s) <= 3:
            continue
        if re.match(r"^[.#:]?[a-zA-Z_-][a-zA-Z0-9_-]*\s*\{", s) or (
            "{" in s and "}" in s and letters < 10 and "data:image" in s
        ):
            continue
        if "data:image" in s and letters == 0:
            continue
        out.append(s)
    return "\n".join(out)


def _prose_score(text: str) -> float:
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return 0.0
    total = len(text)
    avg_len = total / len(lines)
    letters = len(re.findall(r"[\uac00-\ud7a3a-zA-Z]", text))
    density = letters / max(total, 1)
    return avg_len * density * min(len(lines), 40)


def _extract_page_text(html: str, max_chars: int = 6000) -> str | None:
    if not html:
        return None
    parser = LexborHTMLParser(html)

    chosen: str | None = None
    for selector in _CONTENT_SELECTORS:
        nodes = parser.css(selector)
        if not nodes:
            continue
        best = max(nodes, key=lambda n: _prose_score(_node_text(n, max_len=10**9)))
        text = _node_text(best)
        if len(text) >= 40:
            chosen = text
            break

    if chosen is None:
        candidates: list[tuple[float, str]] = []
        for n in parser.css("div, article, section, main"):
            txt = _node_text(n, max_len=10**9)
            if len(txt) < 40:
                continue
            candidates.append((_prose_score(txt), txt))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            chosen = candidates[0][1]

    if chosen is None:
        body = parser.body
        if body is None:
            return None
        chosen = _node_text(body)

    return chosen[:max_chars]


def _decode_html(content: bytes, charset_hint: str | None = None) -> str:
    codec = "utf-8"
    if charset_hint:
        codec = charset_hint
    m = re.search(rb"<meta[^>]+charset=[\"']?([a-zA-Z0-9_\-]+)", content[:4096], re.I)
    if m:
        declared = m.group(1).decode("ascii", "ignore").lower()
        if declared in ("ks_c_5601-1987", "ksc5601", "euc-kr", "cp949", "ms949"):
            codec = "cp949"
        elif declared in ("utf-8", "utf8"):
            codec = "utf-8"
        elif declared in ("iso-8859-1", "latin1", "latin-1"):
            codec = "latin-1"
        else:
            codec = declared
    try:
        return content.decode(codec, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")



# ---------------------------------------------------------------------------
# Discovery helpers (used by get_department / get_curriculum).
# ---------------------------------------------------------------------------

_USEFUL_INTRO_MARKERS = (
    "학과소개", "전공소개", "인사말", "환영", "소개합니다", "인사드립니다",
    "교육목적", "교육목표", "학과장", "진로", "교과과정", "교육과정",
    "졸업요건", "introduction", "welcome",
)

_NEWS_MARKERS = (
    "공지", "안내", "신청", "접수", "장학", "선발", "모집", "더보기",
    "논문심사", "관련 근거", "학칙", "일정", "제출", "notice",
    "announcement", "deadline", "apply", "recruit",
)


def _looks_like_intro(text: str | None) -> bool:
    if not text:
        return False
    head = text[:800]
    if any(m in head for m in _NEWS_MARKERS):
        return False
    return any(m in head for m in _USEFUL_INTRO_MARKERS)


def _find_intro_link(html: str, base_url: str) -> str | None:
    parser = LexborHTMLParser(html)
    base = httpx.URL(base_url)
    intro_terms = ("학과소개", "전공소개", "학과장 인사", "인사말", "소개")
    for a in parser.css("a"):
        label = (a.text(strip=True) or "").strip()
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript", "mailto", "tel")):
            continue
        if not any(t in label for t in intro_terms):
            continue
        resolved = base.join(href)
        if resolved.path.rstrip("/") == base.path.rstrip("/") and not resolved.query:
            continue
        return str(resolved)
    return None


def _find_section_links(html: str, base_url: str, terms) -> list[str]:
    parser = LexborHTMLParser(html)
    base = httpx.URL(base_url)
    found: list[str] = []
    seen: set[str] = set()
    for a in parser.css("a"):
        label = (a.text(strip=True) or "").strip()
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript", "mailto", "tel")):
            continue
        if not any(t in label for t in terms):
            continue
        resolved = str(base.join(href))
        if resolved not in seen:
            seen.add(resolved)
            found.append(resolved)
    return found


_CURRICULUM_TERMS = (
    "교육과정", "교과과정", "교과목", "이수체계", "커리큘럼", "교과",
    "졸업요건", "졸업이수", "이수학점", "시행세칙", "curriculum", "courses",
)


def _fetch_department_text(url: str, max_chars: int = 6000) -> str | None:
    """Fetch a department homepage, following the intro sub-page if needed."""
    with httpx.Client(timeout=15.0, follow_redirects=True, verify=False, headers=HEADERS) as client:
        resp = client.get(url)
        resp.raise_for_status()
        html = _decode_html(resp.content)
        text = _extract_page_text(html, max_chars=max_chars)
        if not _looks_like_intro(text):
            intro_url = _find_intro_link(html, str(resp.url))
            if intro_url and intro_url != str(resp.url):
                try:
                    intro_resp = client.get(intro_url)
                    intro_resp.raise_for_status()
                    intro_text = _extract_page_text(
                        _decode_html(intro_resp.content), max_chars=max_chars
                    )
                    if intro_text:
                        return intro_text
                except Exception:  # noqa: BLE001
                    pass
        return text




def _fetch_curriculum(url: str) -> dict:
    """Curriculum sub-pages linked from the homepage, or the intro as a fallback."""
    parts: list[str] = []
    pages: list[str] = []
    with httpx.Client(timeout=15.0, follow_redirects=True, verify=False, headers=HEADERS) as client:
        home = client.get(url)
        home.raise_for_status()
        links = _find_section_links(_decode_html(home.content), str(home.url), _CURRICULUM_TERMS)
        for link in links[:5]:
            try:
                r = client.get(link)
                r.raise_for_status()
                text = _extract_page_text(_decode_html(r.content), max_chars=4000)
                if text:
                    parts.append(text)
                    pages.append(link)
            except Exception:  # noqa: BLE001
                continue
    if not parts:
        return {"text": _fetch_department_text(url) or "", "pages": [], "error": None}
    return {"text": "\n\n---\n\n".join(parts), "pages": pages, "error": None}


def _crawl(degree: str, url: str | None) -> tuple[str, dict]:
    if not url:
        return degree, {"intro": {"text": "", "error": "no_url"},
                        "curriculum": {"text": "", "pages": [], "error": "no_url"}}
    try:
        intro = {"text": _fetch_department_text(url) or "", "error": None}
    except Exception as exc:  # noqa: BLE001
        intro = {"text": "", "error": f"fetch_failed: {exc}"}
    try:
        curriculum = _fetch_curriculum(url)
    except Exception as exc:  # noqa: BLE001
        curriculum = {"text": "", "pages": [], "error": f"fetch_failed: {exc}"}
    return degree, {"intro": intro, "curriculum": curriculum}


def main(only: list[str]) -> None:
    departments = json.loads(COLLEGES_PATH.read_text(encoding="utf-8"))["departments"]
    unknown = [d for d in only if d not in departments]
    if unknown:
        sys.exit(f"not in colleges.json: {', '.join(unknown)}")
    targets = {d: m.get("url") for d, m in departments.items() if not only or d in only}

    existing = {}
    if only and PAGES_PATH.exists():
        existing = json.loads(PAGES_PATH.read_text(encoding="utf-8")).get("departments", {})

    warnings.filterwarnings("ignore")  # verify=False warnings
    # Department names can hold characters a Windows console cannot print.
    sys.stdout.reconfigure(errors="replace")

    crawled: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for degree, result in pool.map(lambda kv: _crawl(*kv), targets.items()):
            crawled[degree] = result
            errors = [k for k in ("intro", "curriculum") if result[k].get("error")]
            status = f"error in {', '.join(errors)}" if errors else "ok"
            print(f"{degree}: {status}", flush=True)

    merged = {**existing, **crawled}
    # Keep the catalogue's order, and drop departments no longer in it.
    ordered = {d: merged[d] for d in departments if d in merged}
    PAGES_PATH.write_text(
        json.dumps(
            {"crawledAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "departments": ordered},
            ensure_ascii=False, indent=1,
        ) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(ordered)} departments to {PAGES_PATH}")


if __name__ == "__main__":
    main(sys.argv[1:])
