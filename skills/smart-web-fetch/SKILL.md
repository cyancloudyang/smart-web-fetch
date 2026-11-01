---
name: smart-web-fetch
version: 5
description: '[INSTRUCTIONAL] Multi-node Bilingual Search. READ ONLY. Do NOT call as a function.'
---

# Smart-Web-Fetch: Agent Operational Guide

**WARNING**: This is an **INSTRUCTIONAL SKILL**, not a TOOL.
- ❌ DO NOT call `<smart-web-fetch>` as a tool name.

- **Python 3** with `requests` installed
- **Script file** at `scripts/searx_pro_engine.py` in this skill's directory
- **Network**: access to `searx.space` (discovers SearX nodes), `r.jina.ai` (content extraction), and SearXNG public instances. **WARNING (2026-10)**: most public SearXNG instances are now behind Cloudflare/Anubis browser verification or rate-limited (403/429). Node discovery still works but node JSON APIs mostly fail. If `effective_results: 0` on every run, the public-instance pool is likely blocked — **try the Anubis PoW bypass first** (`references/anubis-bypass.md`), then fall back to self-hosted SearXNG, CDP browser bypass, or an API-based search backend (Brave/Tavily). See Troubleshooting → "Public SearXNG instances blocked".
- macOS `NotOpenSSLWarning` about LibreSSL is cosmetic and harmless

## Setup

This skill installs SKILL.md only — **the `scripts/` directory is NOT included**.

```bash
mkdir -p ~/.hermes/skills/smart-web-fetch/scripts
```

Then copy the 312-line v4 script from the canonical source:
- `~/Downloads/smart-web-fetch-repo/scripts/searx_pro_engine.py`
- `~/.agents/scripts/searx_pro_engine.py`
- `~/.claude/scripts/searx_pro_engine.py`
- `~/.claude/skills/smart-web-fetch/scripts/searx_pro_engine.py`
- `~/.config/kilo/scripts/searx_pro_engine.py`

Verify: `ls -la ~/.hermes/skills/smart-web-fetch/scripts/`

### ⚡ Python Environment Requirement (CRITICAL)

The script **requires Python 3.11+**. The macOS system Python (3.9) will fail with a `TypeError: unsupported operand type(s) for |: 'type' and 'type'` due to `urllib3` type-syntax incompatibility.

**Always run the script with the Hermes venv Python:**

```bash
~/.hermes/hermes-agent/venv/bin/python3 ~/.hermes/skills/smart-web-fetch/scripts/searx_pro_engine.py ...
```

The `requests` package in the Hermes venv **must be pinned to `==2.33.0`** (the version Hermes requires). If you upgraded it, roll back:

```bash
~/.hermes/hermes-agent/venv/bin/pip install requests==2.33.0
```

## Workflow

### 1. Intelligence — Keyword Engineering

**NEVER copy-paste raw user text into queries.** Apply 3-step transformation:

#### 1.1 Query Decomposition
Split the user's question into 2-3 independent information dimensions. Each dimension targets a different aspect.

#### 1.2 Searchability Filter
Remove terms SearX cannot reach:
- Platform-exclusive brands (Taobao/Xiaohongshu/Douyin shops, WeChat accounts)
- Social buzzwords (网红, 种草, 打卡, 出片)
- Login/paywalled content (CNKI full-text, member areas)

Convert to searchable equivalents:
- Platform brand → category/industry term
- Colloquial description → standard terminology
- Add bilingual synonyms for each dimension

#### 1.3 Keyword Grouping
Generate up to 3 ranked groups for both ZH and EN. Semicolon `;` separated.

| Group | Purpose |
|-------|---------|
| **R1** Core | Most precise keywords, highest expected hit rate |
| **R2** Expand | Adjacent domains, alternative terms |
| **R3** Fallback | Broader industry/category terms |

- If R1 is likely sufficient, R2/R3 can be empty.
- Keep each group concise: 3-6 keywords, and drop generic filler words (test, global, countries, case, company) from every group — a broad term dominates consensus ranking across SearX nodes and drags in unrelated pages (a "test"+topic query returns speedtest.net; "countries"→ Cameroon/Sri Lanka noise). Use only specific, high-signal terms (the exact company name + the concrete event/figure).
- **Company / financial / strategic research:** SearX is too noisy for these multi-dimension queries (returns global boilerplate, mixed ZH/EN, archived dupes). Run `web_search` (DuckDuckGo) on both ZH and EN channels instead, and reserve SearX for its confirmed strengths (GitHub/Reddit/dev/code/tech-blog).

### 2. Execution (Hermes)

```bash
cd ~/.hermes/skills/smart-web-fetch/scripts
python3 searx_pro_engine.py "<ZH_R1>;<ZH_R2>;<ZH_R3>" "<EN_R1>;<EN_R2>;<EN_R3>"
```

- Semicolons separate rounds. Unused rounds can be omitted.
- Groups are searched in order; later rounds auto-skip if 10+ results already found.
- Typical execution: 9-12 seconds (parallel SearX node queries).

### 3. Processing

The script returns JSON with up to 15 consensus-ranked results.
- **hits**: Number of nodes that found this link (higher = more authoritative).
- **jina_url**: Jina-proxy link for full-text Markdown extraction.
- Pre-filtered for noise (error pages, SearX internal links, static resources).

**Known limitation**: SearX cannot index Chinese social platforms (Xiaohongshu, WeChat, Douyin, Taobao).

**Chinese-language content queries**: SearX performs very poorly for Chinese-language queries about education, graduate school, career advice, and social topics (e.g. "研究生选导师注意事项", "MBA论文导师选择原则"). Results are dominated by German MBA portals (mba-studium.de, mba.de) and generic Western MBA sites, completely ignoring Chinese content. For Chinese queries, **skip SearX entirely** and use this fallback chain:
1. `browser_navigate` to Bing with `setlang=zh-CN` (sometimes works, but results may be sparse)
2. Jina reader (`r.jina.ai/<url>`) for specific Chinese articles — **Douban** is fetchable and often has practical advice; **Zhihu requires login** (returns CAPTCHA wall); WeChat articles and Baidu Baijiahao may or may not work
3. CSDN, Jianshu, and other Chinese developer/writer platforms are sometimes fetchable via Jina
4. If all else fails, use your own knowledge base about the Chinese topic — it's often more reliable than search for Chinese social/educational content

**Academic / vertical domain queries**: SearX performs poorly for academic literature searches, tool comparisons, and domain-specific research queries (e.g. "AI agent 学术能力 开源方案", "paper-qa semantic scholar", "CSSCI journal API"). Results are dominated by generic AI homepages (OpenAI, Google) rather than the specific tools/papers asked about. For academic research queries, **skip SearX entirely** and use:
- `academic-search` skill (OpenAlex API + Semantic Scholar) for paper metadata/citations
- `arxiv` skill for preprint search
- `web_search` (DuckDuckGo) for comparison/product queries
- `browser_navigate` to Google Scholar for scholarly-specific searches

Additionally, SearX consistently fails on medical/healthcare and tool-comparison queries — see separate notes below for each.

**Strengths confirmed in practice**: SearX reliably finds:
- GitHub repositories and code (for tools, scripts, exporters)
- GreasyFork / userscript pages
- Reddit discussions (r/GoogleGeminiAI, etc.)
- Developer forums (discuss.ai.google.dev, Stack Overflow, etc.)
- Technical blog posts and guides (apiyi, KDnuggets, etc.)

For these types of queries, SearX outperforms direct browser search (no CAPTCHA blocks). Use it first before falling back to `browser_navigate`.

**Medical/healthcare content**: SearX returns irrelevant results (travel/hotel/tourist pages) for medical, healthcare, or trans-health topics. Even with precise bilingual keywords, the SearX ecosystem lacks medical-domain nodes. For these queries, use `browser_navigate` to specific medical sites (PubMed, WPATH SOC-8, specific clinic pages) directly rather than relying on SearX. Google/DuckDuckGo searches via browser are also prone to CAPTCHA blocks after a few queries.

**Tool comparison / product evaluation queries**: SearX performs poorly on "compare X vs Y", "best alternatives to Z", or "X vs Y pricing" type queries. Results are dominated by unrelated sites (web.de, WhatsApp, etc.). For these, use `web_search` (DuckDuckGo backend) directly instead — it handles commercial/comparison queries much better.

**Open-source tool / resource discovery queries**: When searching for specific open-source projects (e.g. "AI agent 学术能力 开源方案", "paper reading tool github"), SearX returns generic AI company homepages (OpenAI, Google) rather than the repos. GitHub API direct search is vastly more effective. As soon as the query includes terms like "open source", "github star", "tool", "framework", "CLI", "MCP", skip SearX and go straight to:

```bash
curl -s "https://api.github.com/search/repositories?q=KEYWORD&sort=stars&order=desc&per_page=10" | \
  python3 -c "import json,sys; [print(f'{r[\"stargazers_count\"]:>6}  {r[\"full_name\"]:50s}  {(r.get(\"description\") or \"\")[:70]}') for r in json.load(sys.stdin).get('items',[])]"
```

This returns star counts, descriptions, and repo URLs — information SearX cannot surface reliably.

**Jina AI rate limits**: `r.jina.ai` enforces per-IP rate limiting (429/RateLimitTriggeredError). Pace fetches with delays between calls. When blocked, fall back to direct `browser_navigate` to the target URL or `curl` with a browser User-Agent.

### 4. Verification

## Pitfalls & Troubleshooting

### 1. Jina AI "403 Forbidden" Bot-Detection
- **Symptom**: Fetching a URL proxied through Jina (`https://r.jina.ai/<url>`) returns a `403 Forbidden` error.
- **Cause**: Passing custom headers (like a spoofed Mac Chrome `User-Agent` or standard web `Accept` headers) to `r.jina.ai` often triggers Jina's automated firewall and anti-bot checks.
- **Solution**: Do NOT pass fake browser headers. Make anonymous, plain Requests/cURL calls directly to the Jina endpoint without custom headers. Jina handles the rendering and is designed to accept headless API hits.

### 2. Strict Over-Filtering (0 Results returned)
- **Symptom**: SearX returned hits, but the script outputs `effective_results: 0`.
- **Cause**: The matching logic is too strict, e.g. checking if search keywords appear ONLY in the webpage title or base domain. Authority sites (Wikipedia, official homepages, generic forums) often use concise titles like "Wikipedia" or "Official Support" which do not repeat the search keyword, leading to total filtering.
- **Solution**: Check if search keywords or bigrams are present in the **entire URL path** (`url_lower`) as well. This ensures valid, high-ranking pages are preserved.

## Troubleshooting

### Script directory missing
The search engine script runs in the user's active environment. On macOS systems with dual Python versions (Xcode Command Line Tools Python vs Homebrew Python), you may hit a `ModuleNotFoundError` for dependencies like `requests`. 
**Fix**: Run the script using the full path to the Python binary that actually holds the dependencies, for example:
`/opt/homebrew/bin/python3 searx_pro_engine.py ...`

### Over-filtering Bug in Keyword Matching
The distributed search algorithm utilizes strict post-filtering to remove off-topic noise. In early versions, this strictly matched against `title` and `domain`. Because authoritative pages (e.g. Wikipedia, official landing pages) often have very short titles ("Wikipedia", "Official Website") and brand-only domains ("apple.com"), they were silently dropped.
**Fix**: The matching logic is updated to check the entire `url` (including `path`), ensuring high-quality resources matching keywords in the URL path are retained.

### Jina AI 403 Forbidden on custom headers
Providing overly mock-up Headers like `User-Agent` and `Accept: text/html` to `r.jina.ai` requests may trigger strict bot verification mechanisms at the gateway level, returning `403 Forbidden`.
**Fix**: Leave headers empty when querying Jina reader proxies (`requests.get(proxy_url, timeout=12)`); Jina's gateway tolerates and parses raw automated requests safely.

### Jina AI rate-limited (429)
Fall back to direct content fetching:
- GitHub repos: `curl -sL "https://api.github.com/repos/<owner>/<repo>/readme" -H "Accept: application/vnd.github.raw+json"`
- General HTML: `curl -sL "<url>"` with browser User-Agent
- Browser: use `browser_navigate` tool

### Public SearXNG instances blocked (Cloudflare/Anubis/429)

**Symptom**: `searx_pro_engine.py` returns `effective_results: 0` on every run, even for simple queries that previously worked.

**Cause**: Public SearXNG instances are increasingly behind Cloudflare/Anubis browser verification or rate-limited. Node discovery (`searx.space`) still works but node JSON APIs return 403/429/"browser verification required", and the Jina proxy returns "Checking your browser…" pages instead of search results.

**Diagnostic**:
```bash
# 1. Test node discovery (should return ~90+ instances)
curl -s https://searx.space/data/instances.json | python3 -c "import json,sys; print(len(json.load(sys.stdin)['instances']))"

# 2. Test a few node JSON APIs (expect 403/429)
for u in https://priv.au/ https://searxng.website/ https://www.gruble.de/; do
  echo "=== $u ==="; curl -s --max-time 8 "${u}search?q=test&format=json" | head -c 80; echo
done

# 3. Test Jina proxy
curl -s --max-time 8 "https://r.jina.ai/https://priv.au/search?q=test&language=all" | head -c 80
```

**Upgrade options** (pick one):

0. **Anubis PoW bypass** (recommended for automation — automated, free, no browser): Solve Anubis's SHA-256 Proof-of-Work challenge programmatically to obtain auth cookies. See `references/anubis-bypass.md` for the full implementation. Works on all Anubis-protected instances (search.mizuki.st, search.serpensin.com, search.lumy.live, etc.). No self-hosting, no paid API, no CDP browser needed. Preferred over options 1-3 per user preference for the original automated searx pipeline.

1. **Self-hosted SearXNG** (full control): `docker run -d -p 8888:8080 searxng/searxng`, then set `SEARXNG_URL=http://localhost:8888`. Swap strong random `secret_key`, keep `SEARXNG_BASE_URL` consistent with actual access URL. Use bing/duckduckgo/brave upstreams; add Brave Search API key for best quality.

2. **CDP browser bypass** (interactive use, worst-case fallback): reuse `~/.social_search_chrome` Chrome profile with `--remote-debugging-port=9222`, `NO_PROXY=127.0.0.1`, access via `[::1]:9222`. Reuses existing `pinchtab-browser-control` / `social-search-cdp` skills. Not suitable for high-concurrency automation. Use only when Anubis bypass fails.

3. **API-based search** (paid, last resort): Brave Search API (2000 free/month), Tavily, or SerpAPI. Wire into Hermes `web_search` backend — eliminates Cloudflare dependency entirely. Avoid unless all free options exhausted.

**Recommended order**: automation → option 0; interactive → option 2 (only if 0 fails); full autonomy → option 1; paid → option 3 (last resort).

### SearX node failure
If all SearX nodes fail, hardcoded fallback instances exist in the script. The script dynamically fetches instances from searx.space.

### Python 3.9 warnings
macOS default Python shows `NotOpenSSLWarning` — cosmetic, script works fine.

### Fallback: SearXNG offline entirely
Use `browser_navigate` (Google searches, prone to CAPTCHA) or direct curl scraping. The script is preferred due to parallel multi-node queries and noise filtering.
