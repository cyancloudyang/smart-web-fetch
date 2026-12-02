---
name: smart-web-fetch
version: 6
description: '[INSTRUCTIONAL] Multi-node bilingual SearXNG search with node health diagnostics. READ ONLY. Do NOT call as a function.'
---

# Smart-Web-Fetch v6 — Agent Operational Guide

**This is an INSTRUCTIONAL SKILL, not a TOOL.** Never call `smart-web-fetch` as a
tool name. You run the bundled script from a shell.

## What it is (and what it is not)

A multi-node SearXNG client that queries several public instances in parallel,
ranks by cross-node consensus, and reports **why** each node failed. It is not a
general search replacement: most public instances are behind browser gates now
(see `references/node-failure-taxonomy.md`), and the host's built-in
`web_search` / `web_extract` are better for ordinary lookups.

Use it when you want any of:

- **consensus ranking** — a URL returned by several independent instances;
- **developer/tech discovery** — GitHub repos, Reddit threads, Stack Overflow, technical blogs;
- **bilingual pairing** — one question asked in Chinese and English in one run;
- **an auditable run** — every attempt classified, full per-node log in `run.json`.

Route elsewhere for these, which are measured dead ends for SearXNG:

| Query type | Use instead |
|---|---|
| Chinese social platforms (Xiaohongshu, WeChat, Douyin, Taobao) | not indexable — browser/CDP profile |
| Academic literature | `academic-search` (OpenAlex, Semantic Scholar), `arxiv` |
| Medical / trans-health | PubMed, WPATH SOC-8, clinic sites directly |
| Company / financial / strategy | `web_search` on both ZH and EN channels |
| Product comparison ("X vs Y pricing") | `web_search` |
| Open-source project discovery ("github star", "framework", "CLI") | GitHub Search API (recipe below) |

## Requirements

- Python **3.11+** (`urllib3` type syntax fails on 3.9 with
  `TypeError: unsupported operand type(s) for |`).
- `requests==2.33.0` (see `requirements.txt`). On a Hermes host the venv Python
  satisfies both: `~/.hermes/hermes-agent/venv/bin/python3`.
- Reachability of `searx.space`, the instances, and `r.jina.ai`.

## Install

```bash
git clone https://github.com/cyancloudyang/smart-web-fetch.git
cp -R smart-web-fetch/skills/smart-web-fetch <your-agent-skill-dir>/
```

Copy the **whole directory** — `SKILL.md`, `scripts/`, `references/`. A SKILL.md
without `scripts/` cannot run; without `references/` you lose the failure
taxonomy and the Anubis notes.

## Run

```bash
python3 <skill-dir>/smart-web-fetch/scripts/searx_pro_engine.py \
  "<ZH_R1>;<ZH_R2>;<ZH_R3>" "<EN_R1>;<EN_R2>;<EN_R3>"
```

Semicolons separate escalation rounds (R1 core → R2 expand → R3 fallback).
Pass `""` to skip a channel. Later rounds auto-skip once enough results exist.
Typical run: 8-25 s (direct attempts first, Jina escalation second).

Flags that matter:

| Flag | Why |
|---|---|
| `--out FILE` | write the deliverable JSON plus `FILE.manifest.json` |
| `--workdir DIR` | where `run.json` (intermediates) lands; default `$TMPDIR/smart-web-fetch/<run-id>` |
| `--searxng URL` | use one instance, skip discovery; `SEARXNG_URL` env makes it the default |
| `--channels direct,jina` | default pair; `direct` alone is faster but usually gated |
| `--doctor` | live census of the fleet, rewrites the health cache |
| `--self-test` | offline unit checks, no network |
| `--allow-gov` | keep `gov.*` results (dropped by default) |
| `--no-filter` | disable the relevance post-filter when recall beats precision |
| `--min-relevance N` | raise to 4-6 for noisy multi-word queries |
| `--direct-budget SEC` | seconds on direct nodes before escalating (default 6) |

Exit codes: `0` results, `2` ran but produced nothing (degraded), `1` usage
error/exception. Read `2` as "channel refused", not "the content does not exist".

## Read the output correctly

```jsonc
{
  "meta": {
    "version": 6,
    "effective_results": 15,
    "elapsed_sec": 15.3,
    "channels": ["direct", "jina"],
    "nodes_tried": 8, "nodes_ok": 4,
    "failure_summary": {"GATED": 21, "OK": 7},  // taxonomy, not guesses
    "degraded": false,
    "degrade_reasons": [],
    "workdir": ".../smart-web-fetch/<run-id>",  // run.json lives here
    "report": ".../run.json"
  },
  "results": [
    {"title": "...", "url": "...", "hits": 2, "score": 0.13,
     "lang": "zh", "jina_url": "https://r.jina.ai/https://..."}
  ]
}
```

- `hits` = distinct nodes that returned the URL. `hits >= 2` is a real consensus
  signal; `hits == 1` means one node had it.
- Results are **interleaved by language**. EN results out-score ZH ones, so a
  plain sort silently drops the Chinese half of a bilingual query.
- `degraded: true` + `rate_limited_responses` / `challenge_walls` means the fleet
  refused you. Fall back to `web_search` / `web_extract`; do not retry in a loop.

## Three planes (do not mix them)

| Plane | Where | Rule |
|---|---|---|
| code | `scripts/searx_pro_engine.py` | versioned, host-agnostic, no absolute paths, no secrets |
| intermediates | `--workdir` (`run.json`, per-node events) | disposable, auto-pruned, never committed |
| deliverable | stdout or `--out` + `.manifest.json` | the only thing worth keeping; manifest pins query hash, engine hash, env |

Save human-facing results with `--out <artifact-dir>/results.json`; leave
`run.json` in the temp plane.

## Keyword engineering (mandatory, unchanged)

Never paste raw user text into a query.

1. **Decompose** the question into 2-3 independent dimensions.
2. **Filter for searchability**: drop platform-exclusive brands, social
   buzzwords (网红, 种草, 打卡), paywalled sources; convert colloquial phrasing
   to standard terminology.
3. **Group** into R1 (core, 3-6 high-signal terms), R2 (adjacent), R3 (broad).
   Drop generic filler (`test`, `global`, `countries`, `case`, `company`) from
   every group: one broad term dominates the consensus ranking and drags in
   unrelated pages ("test"+topic returns speedtest.net).

Send Chinese in the ZH slot and English in the EN slot. The engine uses
`language=zh-CN` for ZH because that is what returns Chinese results —
`language=all` returns YouTube boilerplate for Chinese queries (measured).

## Channel ladder (in order)

1. **`--searxng http://localhost:8888`** — self-hosted. Fastest, and the only
   setup that does not degrade with the public fleet:
   `docker run -d -p 8888:8080 searxng/searxng`.
2. **direct** (default, 6 s budget) — JSON first, HTML second, Anubis PoW solved
   automatically, 429s and gates classified and skipped.
3. **jina** (`r.jina.ai`, automatic escalation) — renders the JS gates and uses a
   different egress IP, at 20 requests/minute and 3-15 s per page.
4. **built-in `web_search` / `web_extract`** — when the run comes back degraded.
5. **browser** (`browser_exec`, CDP profile) — last resort for one specific page.

## Maintenance

- Run `--doctor` after a long gap or when results look wrong. It writes
  `~/.cache/smart-web-fetch/nodes.json` (override: `SWF_HEALTH_FILE`), so the
  next search skips known-dead nodes.
- Cache TTLs are deliberate: 10 min for `RATE_LIMITED`, 1 h for network
  failures, 6 h for the rest. Delete the file for a cold start.
- `--self-test` and `python -m unittest discover -s tests` must pass before you
  trust a modified engine.

## Troubleshooting

| Symptom | Meaning | Action |
|---|---|---|
| `effective_results: 0`, `failure_summary.GATED` high | instances 302 `/search` to a browser gate (Portico, Anubis JS, Substation) | Jina (default) or self-host |
| `failure_summary.RATE_LIMITED` high | egress IP throttled fleet-wide | wait, lower `--max-nodes`, or self-host |
| `failure_summary.CHALLENGE_ANUBIS` high | PoW unsolved or Anubis in block mode | `--doctor` to see which; block mode is permanent |
| Results present but off-topic | filter too loose | `--min-relevance 4`, tighter R1 |
| Real pages exist but nothing matches | filter too strict | `--no-filter`, then inspect `run.json` |
| `ModuleNotFoundError: requests` | wrong interpreter | run with the interpreter that owns `requests` |
| Jina `403 Forbidden` | custom headers on `r.jina.ai` | call the reader with no custom headers |

### GitHub project discovery (skip SearX entirely)

```bash
curl -s "https://api.github.com/search/repositories?q=KEYWORD&sort=stars&order=desc&per_page=10" | \
  python3 -c "import json,sys; [print(f'{r[\"stargazers_count\"]:>6}  {r[\"full_name\"]:50s}  {(r.get(\"description\") or \"\")[:70]}') for r in json.load(sys.stdin).get('items',[])]"
```

Returns stars, descriptions and URLs — information the SearX fleet surfaces
unreliably.
