# Chat Assistant

A Next.js chat UI backed by Groq (via the OpenAI SDK), with degree
recommendations served by a separate Python MCP server running on Cloudflare
Workers.

```
Browser ──▶ Next.js /api/chat ──▶ Groq (tool-calling loop)
                         │
                         └──▶ MCP client ──▶ Python Worker MCP server (mcp/src/entry.py)
                                                  ├──▶ colleges.json (+ offerings)
                                                  └──▶ pages.json (crawled homepages)
```

The browser only talks to the Next.js API routes. The model is reached
server-side (`lib/openai.ts`), so the API key never reaches the browser.

The chat uses MCP as intended: on connect, `lib/mcp.ts` reads the server's
instructions and discovers its tools with `listTools`, and the route offers
those tools to the model as native tool definitions. The model picks the tools
and arguments itself, in a loop of up to five rounds, and answers from their
results. Adding or changing a tool in `mcp/src/entry.py` needs no client change.
How to use the tools (canonical Korean names, which tool fits which question,
the department list) lives in the server's instructions and tool descriptions;
the app prompt in `app/api/chat/route.ts` only covers presentation and
language, and names no tools. `fetch_text` only fetches `khu.ac.kr` pages: the
server checks every request, redirects included, so chat users cannot make it
fetch other or internal addresses.

## Development

```sh
pnpm install
pnpm dev                  # runs the MCP Worker locally and `next dev` together
```

`pnpm dev:mcp` runs the Worker on its own at http://127.0.0.1:3100/mcp, in the
local Workers runtime (`pywrangler dev`; needs `uv` and Node). Put a
`MCP_TOKEN=...` line in `mcp/.dev.vars` (git-ignored) to test the token check.

## MCP server (Cloudflare Python Worker)

`mcp/` is a Python Worker: `src/entry.py` speaks MCP's Streamable HTTP
transport statelessly (JSON responses, no sessions or SSE) at `/mcp`, and
`src/catalogue.py` holds the tool logic. It uses only the standard library, so
there is nothing to vendor and the startup snapshot stays small. The data files
in `mcp/src/` are bundled with the Worker and parsed once at deploy time.

Only `fetch_text` fetches live. `get_department` and `get_curriculum` serve
`mcp/src/pages.json`, a copy of each department's homepage intro and curriculum
pages made by `mcp/crawl_pages.py`. Scraping those sites on every request would
not fit the Workers free plan's 10 ms CPU limit, and some of them need
certificate checks turned off, which a Worker cannot do. Refresh the copy now
and then, then redeploy:

```sh
pnpm crawl:pages                  # all departments (uv run mcp/crawl_pages.py)
uv run mcp/crawl_pages.py 수학과   # just some, merged into pages.json
pnpm deploy:mcp
```

Deploy:

```sh
npx wrangler login                                   # once
pnpm deploy:mcp                                      # uv run pywrangler deploy, in mcp/
cd mcp && uv run pywrangler secret put MCP_TOKEN     # recommended: require a token
```

## Production

```sh
pnpm deploy:mcp
pnpm build
pnpm start
```

Set `GROQ_KEY` (and optionally `GROQ_MODEL`), plus `MCP_SERVER_URL` (the
Worker's `https://<name>.<subdomain>.workers.dev/mcp`) and `MCP_TOKEN` (if the
Worker has that secret), in `.env`.

## Study recommendations

When the user asks what to study (e.g. "what should I study?", "recommend a
major"), the model calls the `search_catalogue` MCP tool (`mcp/src/entry.py`) with
a Korean summary of the interest, which ranks departments in `colleges.json`,
together with `get_catalogue` for related departments. The app prompt asks for
at least three degrees — leading with the direct matches and filling in with
related departments when there are fewer than three.

## Lecture timetable (`offerings` in `colleges.json`)

`scripts/crawl-lectures.ts` pulls the course timetable from the Kyung Hee
registration system (`https://sugang.khu.ac.kr`, 종합시간표 조회) for the
colleges in `colleges.json` and merges it into `colleges.json` under the
top-level `offerings` key. There is no separate timetable file.

```sh
pnpm crawl:lectures                       # current + previous semester
pnpm crawl:lectures --term 20             # only the current year's 2학기
pnpm crawl:lectures --previous            # the two semesters before the current one
node scripts/crawl-lectures.ts --year 2026 --term 20
node scripts/crawl-lectures.ts --out offerings-2026-1.json   # scratch file
```

Without `--term` the run crawls the **current semester and the previous one**,
keyed by term code. The current semester is resolved in Seoul time: 1학기 is
Mar–Aug (`10`), 2학기 is Sep–Dec (`20`), and Jan–Feb still counts as the previous
year's 2학기. So the default run during 2026-2학기 fetches `202620` + `202610`,
and during 2026-1학기 fetches `202610` + `202520`.

Pass `--term` to crawl a single semester instead: `10` (1학기), `20` (2학기),
`15` (여름계절) or `25` (겨울계절) — combined with `--year` for a past year.

`--previous` (or `-p`) steps each target one semester back — 1학기 becomes the
previous year's 2학기, 2학기 becomes the same year's 1학기:

| given | previous |
| --- | --- |
| 2026 1학기 (`10`) | 2025 2학기 (`20`) |
| 2026 2학기 (`20`) | 2026 1학기 (`10`) |
| 2026 여름계절 (`15`) | 2026 1학기 (`10`) |
| 2026 겨울계절 (`25`) | 2026 2학기 (`20`) |

With the default (two semesters) it shifts both, so during 2026-2학기
`--previous` covers `202610` + `202520`. It composes with `--year`/`--term`
(`--year 2026 --term 10 --previous` → 2025-2).

Merge semantics: `offerings` is keyed by term code, so a run replaces only the
semesters it crawled and keeps any other semester already in the file. If one of
the two default semesters has no published data yet (e.g. next year's 1학기), it
is reported and skipped rather than failing the whole run.

The merge is textual: only the trailing `offerings` member is rewritten, so the
hand-curated `departments` section keeps its formatting.
When a user asks which lectures a department offers ("what lectures does the
Big Data department have?"), the model calls the `get_lectures` MCP tool
(`mcp/src/entry.py`) — a read of the `offerings` data, not a website scrape — and
answers with the course list, translating Korean course titles to English when
the user writes in English.

What it does:

1. `GET /` → `/login?attribute=loginFrame` → `/core?attribute=coreLectureList`
   opens the same search form a browser gets when clicking the
   `onclick="fnLoad(urlCoreLectureList,'this')"` menu item. The `#p_daehak`
   (college) options come from `/resources/data/data_<year>.js`, which the
   script evaluates directly.
2. For each college in `colleges.json`, it reads that college's departments
   (`dh` = college code) from the same data file — a college code on its own
   returns no rows, lectures are keyed by department code.
3. Each department is queried through
   `/core?attribute=lectListJson&...&p_major=<code>`. The site only allows one
   such call per session, so every query opens a fresh session.
4. Departments are matched back to `colleges.json` names (`catalogue`); names
   the site has since renamed are handled by `RENAMES`, and anything still
   unmatched is reported as `! not offered this term`.

`colleges.json` shape:

```jsonc
{
  "departments": {
    "경제학과": { "college": "정경대학", "url": "https://econ.khu.ac.kr",
                 "credits1": 39, "credits2": 21 }
  },
  "offerings": {
    "202610": { "source": "...", "year": 2026, "term": 10, "termCode": "202610",
                "semester": "2026-1학기", "fetchedAt": "...",
                "fieldGbLegend": {...}, "colleges": [...] },
    "202620": {
      "source": "https://sugang.khu.ac.kr/core?attribute=lectListJson",
      "year": 2026, "term": 20, "termCode": "202620",
      "semester": "2026-2학기", "fetchedAt": "2026-11-09T09:47:02.986Z",
      "fieldGbLegend": { "05": { "ko": "전공선택", "en": "Elective Major Studies" } },
      "colleges": [
        { "college": "College of Politics & Economics", "collegeKo": "정경대학",
          "collegeCd": "A00422", "lectureCount": 202,
          "departments": [
            { "name": "경제학과 경제학", "code": "A00430", "catalogue": "경제학과",
              "lectureCount": 39,
              "lectures": [
                { "subjectCd": "ECON3064", "name": "부동산경제분석",
                  "credits": 3, "fieldGb": "05", "campus": "서울", "note": null }
              ] }
          ] }
      ]
    }
  }
}
```

`fieldGb` codes are expanded in `offerings.fieldGbLegend` (Korean + English).
