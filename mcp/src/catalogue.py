"""Catalogue tools: pure Python, standard library only.

The data is read once at import. On Cloudflare that happens at deploy time and
is kept in the Worker's memory snapshot, so requests never re-parse the JSON.

- colleges.json: departments and the crawled lecture timetable (`offerings`),
  written by scripts/crawl-lectures.ts.
- pages.json: each department's homepage intro and curriculum pages, crawled
  ahead of time by crawl_pages.py. Fetching and parsing those sites live would
  not fit the Workers CPU limit, and some of them have certificates a Worker
  cannot accept.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent


def _read_json(name: str) -> dict[str, Any]:
    path = _HERE / name
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


DATA: dict[str, Any] = _read_json("colleges.json")
PAGES: dict[str, Any] = _read_json("pages.json")

# Some degrees in colleges.json are now published by the registration system
# under a single merged department, so the crawled row has `catalogue: null`
# (it cannot be matched back to one catalogue name). Map each of those
# catalogue degrees to the merged department's registration `code` so their
# lectures are still attributed to them.
_MERGED_DEPARTMENT_CODES: dict[str, set[str]] = {
    "소재·발광소자학": {"A11136"},  # merged into 미래정보디스플레이학부
    "구동소자·시스템학": {"A11136"},
}


def _norm(s: str) -> str:
    """Lowercase, strip, and collapse whitespace for matching."""
    return re.sub(r"\s+", " ", (s or "").lower().strip())


ENTRIES: list[dict[str, Any]] = [
    {
        "degree": degree,
        "college": meta["college"],
        "url": meta.get("url"),
        "macro_credits": meta.get("credits1"),
        "micro_credits": meta.get("credits2"),
    }
    for degree, meta in (DATA.get("departments") or {}).items()
]


def find_degree(degree: str) -> dict[str, Any] | None:
    """Return the catalogue entry whose canonical name matches `degree`."""
    target = _norm(degree)
    if not target:
        return None
    for suffix in (
        " department", " dept", " major", " department of",
        "학과", "학부", "전공",
    ):
        if target.endswith(suffix):
            target = target[: -len(suffix)].strip()

    for e in ENTRIES:
        if _norm(e["degree"]) == target:
            return e
    for e in ENTRIES:
        if target in _norm(e["degree"]):
            return e
    return None


def instructions() -> str:
    """Server instructions sent to every client on connect, with the department list."""
    departments = "\n".join(f"{e['degree']} — {e['college']}" for e in ENTRIES)
    return (
        "Catalogue and department-homepage tools for Kyung Hee University.\n"
        "- All names are canonical Korean strings from the catalogue (e.g. "
        "'수학과', '이과대학'). Translate the user's wording into Korean before "
        "calling a tool ('math' -> '수학과', 'college of science' -> '이과대학').\n"
        "- Use the exact degree names from the list at the end of these "
        "instructions; there is no need to look them up first.\n"
        "- What to study / which major fits an interest: call `search_catalogue` "
        "(a short Korean summary of the interest) and `get_catalogue` (credits "
        "and URLs of related departments) together in one turn.\n"
        "- Full list of departments with credits and homepages: `get_catalogue`.\n"
        "- Introduction or general details of one department: `get_department`.\n"
        "- Curriculum, 교과과정/교육과정, 이수체계, graduation requirements "
        "(졸업요건) or required credits: `get_curriculum`.\n"
        "- Lectures/classes/timetable a department offers (강의, 수업, 시간표, "
        "개설강좌): `get_lectures` (not the website).\n"
        "- If a tool returns error 'not_found', call `get_catalogue` and retry "
        "with the exact degree name.\n"
        "- `fetch_text` reads any other Kyung Hee (khu.ac.kr) page, such as a "
        "link found in a department's page; other sites are refused.\n\n"
        "Every department (canonical degree — college), one per line:\n"
        + departments
    )


# ---------------------------------------------------------------------------
# Tools. Each returns a JSON-safe dict (the MCP `structuredContent`).
# ---------------------------------------------------------------------------


def get_catalogue() -> dict[str, Any]:
    return {"result": list(ENTRIES)}


def search_catalogue(interest: str = "", college: str = "") -> dict[str, Any]:
    interest_n = _norm(interest)
    college_n = _norm(college)
    entries = ENTRIES
    if college_n:
        entries = [
            e for e in entries
            if college_n in _norm(e["college"]) or _norm(e["college"]) in college_n
        ]
    if not interest_n:
        return {"result": list(entries)}

    tokens = interest_n.split()

    def score(e: dict[str, Any]) -> int:
        name = _norm(f"{e['degree']} {e['college']}")
        return sum(1 for t in tokens if t in name) + (2 if interest_n in name else 0)

    scored = [(score(e), i, e) for i, e in enumerate(entries)]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return {"result": [e for s, _, e in scored if s > 0]}


def _crawled(entry: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return ((PAGES.get("departments") or {}).get(entry["degree"]) or {}).get(kind)


def get_department(degree: str) -> dict[str, Any]:
    entry = find_degree(degree)
    if entry is None:
        return {"degree": None, "college": None, "url": None,
                "text": f"No degree matched {degree!r}.", "crawled_at": None,
                "error": "not_found"}
    base = {"degree": entry["degree"], "college": entry["college"], "url": entry["url"],
            "crawled_at": PAGES.get("crawledAt")}
    if not entry["url"]:
        return {**base, "text": "", "error": "no_url"}
    page = _crawled(entry, "intro")
    if page is None:
        return {**base, "text": "", "error": "not_crawled"}
    return {**base, "text": page.get("text") or "", "error": page.get("error")}


def get_curriculum(degree: str) -> dict[str, Any]:
    entry = find_degree(degree)
    if entry is None:
        return {"degree": None, "college": None, "url": None,
                "text": f"No degree matched {degree!r}.", "pages": [],
                "crawled_at": None, "error": "not_found"}
    base = {"degree": entry["degree"], "college": entry["college"], "url": entry["url"],
            "crawled_at": PAGES.get("crawledAt")}
    if not entry["url"]:
        return {**base, "text": "", "pages": [], "error": "no_url"}
    page = _crawled(entry, "curriculum")
    if page is None:
        return {**base, "text": "", "pages": [], "error": "not_crawled"}
    return {**base, "text": page.get("text") or "", "pages": page.get("pages") or [],
            "error": page.get("error")}


def get_lectures(degree: str, term_code: str = "") -> dict[str, Any]:
    entry = find_degree(degree)
    if entry is None:
        return {"degree": None, "college": None, "url": None, "semesters": [],
                "error": "not_found"}

    offerings = DATA.get("offerings") or {}
    canonical = entry["degree"]
    if term_code:
        codes = [term_code] if term_code in offerings else []
    else:
        codes = sorted(offerings.keys(), reverse=True)

    extra_codes = _MERGED_DEPARTMENT_CODES.get(canonical, set())
    semesters: list[dict[str, Any]] = []
    for code in codes:
        sem = offerings[code]
        legend = sem.get("fieldGbLegend") or {}
        lectures: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for college in sem.get("colleges", []):
            for dept in college.get("departments", []):
                if dept.get("catalogue") != canonical and dept.get("code") not in extra_codes:
                    continue
                for lec in dept.get("lectures", []):
                    key = (lec.get("subjectCd"), lec.get("name"),
                           lec.get("credits"), lec.get("grade"))
                    if key in seen:
                        continue
                    seen.add(key)
                    fg = lec.get("fieldGb") or ""
                    label = legend.get(fg) or {}
                    lectures.append({
                        "subject_cd": lec.get("subjectCd"),
                        "name_ko": lec.get("name"),
                        "category_en": label.get("en"),
                        "category_ko": label.get("ko"),
                        "field_gb": fg,
                        "credits": lec.get("credits"),
                        "grade": lec.get("grade"),
                        "campus": lec.get("campus"),
                        "note": lec.get("note"),
                    })
        if lectures:
            semesters.append({
                "term_code": code,
                "semester": sem.get("semester"),
                "year": sem.get("year"),
                "lecture_count": len(lectures),
                "lectures": lectures,
            })

    return {"degree": canonical, "college": entry["college"], "url": entry.get("url"),
            "semesters": semesters, "error": None}
