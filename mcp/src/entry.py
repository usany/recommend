"""Kyung Hee catalogue MCP server, as a Cloudflare Python Worker.

Serves MCP's Streamable HTTP transport at /mcp, statelessly: every POST is a
JSON-RPC message (or batch) answered with one JSON response, no sessions and no
server-sent events. That is all a tool-only server needs, and it lets the
Worker run without third-party packages.

Clients discover the tools with `tools/list`, so adding a tool here needs no
client change. Tool logic lives in catalogue.py (pure data) and below
(`fetch_text`, the only tool that fetches live).

If the secret MCP_TOKEN is set, requests must send `Authorization: Bearer <it>`.
"""

from __future__ import annotations

import hmac
import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from js import Object, fetch
from pyodide.ffi import to_js
from workers import Response, WorkerEntrypoint

import catalogue
from extract import decode_html, extract_text

SERVER_INFO = {"name": "kyunghee-catalogue", "version": "2.0.0"}
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = catalogue.instructions()

# ---------------------------------------------------------------------------
# fetch_text: the one live tool. It takes a URL from the client (ultimately a
# chat user), so it may only reach Kyung Hee sites. Redirects are followed by
# hand so that every hop is checked, not just the first URL.
# ---------------------------------------------------------------------------

_ALLOWED_DOMAIN = "khu.ac.kr"
_MAX_REDIRECTS = 5
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ko,en;q=0.8",
}


def _is_allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    return parts.scheme in ("http", "https") and (
        host == _ALLOWED_DOMAIN or host.endswith("." + _ALLOWED_DOMAIN)
    )


def _js(obj: dict[str, Any]):
    return to_js(obj, dict_converter=Object.fromEntries)


async def _get(url: str) -> tuple[str, str]:
    """GET a khu.ac.kr page, following redirects on-domain. Returns (final URL, HTML)."""
    for _ in range(_MAX_REDIRECTS + 1):
        if not _is_allowed(url):
            raise ValueError(f"only {_ALLOWED_DOMAIN} pages can be fetched, not {url!r}")
        resp = await fetch(url, _js({"headers": _HEADERS, "redirect": "manual"}))
        location = resp.headers.get("location")
        if 300 <= resp.status < 400 and location:
            url = urljoin(url, location)
            continue
        if resp.status >= 400:
            raise ValueError(f"HTTP {resp.status}")
        hint = None
        m = re.search(r"charset=([a-zA-Z0-9_\-]+)", resp.headers.get("content-type") or "", re.I)
        if m:
            hint = m.group(1)
        content = (await resp.arrayBuffer()).to_bytes()
        return url, decode_html(content, hint)
    raise ValueError("too many redirects")


async def fetch_text(url: str = "") -> dict[str, str]:
    u = (url or "").strip()
    if not u:
        return {"url": u, "text": ""}
    if not (u.startswith("http://") or u.startswith("https://")):
        return {"url": u, "text": f"Unsupported URL scheme: {u!r}."}
    if not _is_allowed(u):
        return {"url": u, "text": f"Refused: only {_ALLOWED_DOMAIN} pages can be fetched."}
    try:
        final, html = await _get(u)
        # Some KHU pages forward with a script instead of an HTTP redirect.
        m = re.search(r"location\.(?:href|replace)\s*=\s*[\"']([^\"']+)[\"']", html)
        if m:
            target = urljoin(final, m.group(1))
            if target != final and _is_allowed(target):
                final, html = await _get(target)
        text = extract_text(html)
    except Exception as exc:  # noqa: BLE001
        return {"url": u, "text": f"Could not fetch {u} ({exc})."}
    return {"url": u, "text": text}


# ---------------------------------------------------------------------------
# Tool table: name -> (definition, handler). Schemas match the shapes the
# handlers return, so clients can validate `structuredContent`.
# ---------------------------------------------------------------------------

_ENTRY = {
    "type": "object",
    "properties": {
        "degree": {"type": "string"},
        "college": {"type": "string"},
        "url": {"type": ["string", "null"]},
        "macro_credits": {"type": ["integer", "null"]},
        "micro_credits": {"type": ["integer", "null"]},
    },
    "required": ["degree", "college", "url", "macro_credits", "micro_credits"],
}
_ENTRY_LIST = {
    "type": "object",
    "properties": {"result": {"type": "array", "items": _ENTRY}},
    "required": ["result"],
}
_NULLABLE_STR = {"type": ["string", "null"]}
_DEGREE_ARG = {
    "type": "object",
    "properties": {
        "degree": {
            "type": "string",
            "description": "Canonical degree/department name, Korean (e.g. '수학과').",
        },
    },
    "required": ["degree"],
}


def _tool(name, title, description, input_schema, output_schema, handler):
    return name, (
        {
            "name": name,
            "title": title,
            "description": description,
            "inputSchema": input_schema,
            "outputSchema": output_schema,
        },
        handler,
    )


TOOLS = dict([
    _tool(
        "get_catalogue",
        "Get full college catalogue",
        "Return the full, structured college catalogue: every department with "
        "its college, homepage URL, and credit requirements. Call this first to "
        "discover what departments exist. The response is {result: [...]}, a "
        "JSON array of {degree, college, url, macro_credits, micro_credits} "
        "objects.",
        {"type": "object", "properties": {}},
        _ENTRY_LIST,
        catalogue.get_catalogue,
    ),
    _tool(
        "search_catalogue",
        "Search catalogue by interest",
        "Fuzzy-match departments against a free-text interest. Matches against "
        "the canonical Korean department/college names, so `interest` must be "
        "Korean: translate the user's wording first (e.g. 'math data' -> "
        "'수학 데이터'). Optionally restrict to a college. Returns {result: "
        "[...]}, matching {degree, college, url, macro_credits, micro_credits} "
        "objects, best match first, or an empty array when nothing matches. "
        "This is a search tool: it returns ranked facts, not prose.",
        {
            "type": "object",
            "properties": {
                "interest": {
                    "type": "string",
                    "description": "The user's interest or field, in Korean (e.g. '수학', '금융').",
                },
                "college": {
                    "type": "string",
                    "description": "Optional college filter, in Korean (e.g. '이과대학').",
                    "default": "",
                },
            },
            "required": ["interest"],
        },
        _ENTRY_LIST,
        catalogue.search_catalogue,
    ),
    _tool(
        "get_department",
        "Get department homepage introduction",
        "Resolve a canonical Korean degree name to a department and return its "
        "homepage introduction (a crawled copy; crawled_at says when). Use for "
        "general questions about one department. Returns {degree, college, "
        "url, text, crawled_at, error}; text is the cleaned page content and "
        "may be empty if the page could not be read.",
        _DEGREE_ARG,
        {
            "type": "object",
            "properties": {
                "degree": _NULLABLE_STR, "college": _NULLABLE_STR, "url": _NULLABLE_STR,
                "text": {"type": "string"}, "crawled_at": _NULLABLE_STR,
                "error": _NULLABLE_STR,
            },
            "required": ["degree", "college", "url", "text", "error"],
        },
        catalogue.get_department,
    ),
    _tool(
        "get_curriculum",
        "Get department curriculum",
        "Resolve a canonical Korean degree name and return its curriculum/"
        "courses/graduation-requirement pages (a crawled copy; crawled_at says "
        "when). Use for questions about a department's curriculum, courses, "
        "졸업요건 or required credits. Returns {degree, college, url, text, "
        "pages, crawled_at, error} where pages lists the sub-page URLs used.",
        _DEGREE_ARG,
        {
            "type": "object",
            "properties": {
                "degree": _NULLABLE_STR, "college": _NULLABLE_STR, "url": _NULLABLE_STR,
                "text": {"type": "string"},
                "pages": {"type": "array", "items": {"type": "string"}},
                "crawled_at": _NULLABLE_STR, "error": _NULLABLE_STR,
            },
            "required": ["degree", "college", "url", "text", "pages", "error"],
        },
        catalogue.get_curriculum,
    ),
    _tool(
        "get_lectures",
        "Get lectures offered by a department",
        "Return the lectures a department offers, read from the crawled "
        "timetable (`offerings`). This is the canonical course/timetable list "
        "— do not scrape the website for it. Resolve the user's wording to a "
        "canonical Korean degree name first. Optionally pass a term code like "
        "'202620'; omit it to return every crawled semester (newest first). "
        "Returns {degree, college, url, semesters, error} where each semester "
        "has {term_code, semester, year, lecture_count, lectures} and each "
        "lecture has {subject_cd, name_ko, category_en, category_ko, field_gb, "
        "credits, grade, campus, note}.",
        {
            "type": "object",
            "properties": {
                "degree": {
                    "type": "string",
                    "description": "Canonical degree/department name, Korean (e.g. '빅데이터응용학과').",
                },
                "term_code": {
                    "type": "string",
                    "description": "Optional term code like '202620'. Omit to return all crawled semesters.",
                    "default": "",
                },
            },
            "required": ["degree"],
        },
        {
            "type": "object",
            "properties": {
                "degree": _NULLABLE_STR, "college": _NULLABLE_STR, "url": _NULLABLE_STR,
                "semesters": {"type": "array", "items": {"type": "object"}},
                "error": _NULLABLE_STR,
            },
            "required": ["degree", "college", "url", "semesters", "error"],
        },
        catalogue.get_lectures,
    ),
    _tool(
        "fetch_text",
        "Fetch web page text (generic)",
        "Fetch a Kyung Hee University web page (any http(s) URL on khu.ac.kr "
        "or its subdomains) live and return its cleaned, readable text. URLs on "
        "other sites are refused. Returns {url, text} (text may be empty if "
        "extraction failed).",
        {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "A full http(s) URL on khu.ac.kr to fetch."},
            },
            "required": ["url"],
        },
        {
            "type": "object",
            "properties": {"url": {"type": "string"}, "text": {"type": "string"}},
            "required": ["url", "text"],
        },
        fetch_text,
    ),
])

TOOL_LIST = [definition for definition, _ in TOOLS.values()]


# ---------------------------------------------------------------------------
# JSON-RPC / MCP
# ---------------------------------------------------------------------------


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


async def _call_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    if name not in TOOLS:
        raise RpcError(-32602, f"Unknown tool: {name}")
    definition, handler = TOOLS[name]
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        raise RpcError(-32602, "arguments must be an object")
    allowed = definition["inputSchema"]["properties"]
    missing = [k for k in definition["inputSchema"].get("required", []) if k not in args]
    if missing:
        return _tool_error(f"Missing argument(s) for {name}: {', '.join(missing)}")
    kwargs = {k: ("" if v is None else str(v)) for k, v in args.items() if k in allowed}
    try:
        result = handler(**kwargs)
        if hasattr(result, "__await__"):
            result = await result
    except Exception as exc:  # noqa: BLE001
        return _tool_error(f"{name} failed: {exc}")
    return {
        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
        "structuredContent": result,
        "isError": False,
    }


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


async def _dispatch(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOL_LIST}
    if method == "tools/call":
        return await _call_tool(params)
    raise RpcError(-32601, f"Method not found: {method}")


async def _handle_message(msg: Any) -> dict[str, Any] | None:
    """Answer one JSON-RPC message; None for notifications and responses."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid Request")
    if "method" not in msg:
        return None  # a response from the client; nothing to answer
    msg_id = msg.get("id")
    if msg_id is None:
        return None  # notification
    params = msg.get("params") or {}
    try:
        result = await _dispatch(msg["method"], params if isinstance(params, dict) else {})
    except RpcError as err:
        return _rpc_error(msg_id, err.code, err.message)
    except Exception as exc:  # noqa: BLE001
        return _rpc_error(msg_id, -32603, f"Internal error: {exc}")
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _json(body: Any, status: int = 200) -> Response:
    return Response(
        json.dumps(body, ensure_ascii=False),
        status=status,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        path = urlsplit(request.url).path.rstrip("/")
        if path != "/mcp":
            return Response("Kyung Hee catalogue MCP server. Endpoint: /mcp", status=404)

        token = getattr(self.env, "MCP_TOKEN", None)
        if token:
            sent = request.headers.get("authorization") or ""
            if not hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
                return _json(_rpc_error(None, -32001, "Unauthorized"), status=401)

        if request.method != "POST":
            # No server-sent event stream and no sessions to delete.
            return Response(None, status=405, headers={"Allow": "POST"})

        try:
            body = json.loads(await request.text())
        except ValueError:
            return _json(_rpc_error(None, -32700, "Parse error"), status=400)

        if isinstance(body, list):
            replies = [r for r in [await _handle_message(m) for m in body] if r is not None]
            return _json(replies) if replies else Response(None, status=202)

        reply = await _handle_message(body)
        return _json(reply) if reply is not None else Response(None, status=202)
