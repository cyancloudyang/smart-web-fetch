# Node failure taxonomy (measured, not guessed)

Evidence base: one census of all 91 instances published by `searx.space`,
2026-12-02, from a single egress IP (Clash TUN, `13.213.63.75`), one paced
request per instance.

Reproduce with:

```bash
python3 skills/smart-web-fetch/scripts/searx_pro_engine.py --doctor
```

`--doctor` writes the same taxonomy into the health cache
(`~/.cache/smart-web-fetch/nodes.json`, override with `SWF_HEALTH_FILE`), so a
search run starts from observed state instead of hope.

## The classes

| Class | What it means | Evidence | What to do |
|---|---|---|---|
| `OK` | parsed at least one result | ~2-5 instances at any moment | use it |
| `EMPTY` | HTTP 200, real page, zero results | common for language-restricted queries | retry with `language=zh-CN` / `en-US`, not `all` |
| `GATED` | `/search` answered 302 to `/` (or `/portico`) | 20+ instances | needs a browser: Anubis JS, "Portico" captcha policy, Substation, verifyngo, Cloudflare, Gandalf |
| `CHALLENGE_ANUBIS` | Anubis PoW page | 10 instances | solvable via `anubis_bypass()`; block mode (`challenge: null`) is not |
| `CHALLENGE_JS` | JS-only interstitial ("Security check", `__substation_`) | several | no bypass without a real browser |
| `CHALLENGE_CAPTCHA` | CAP widget / hCaptcha / Turnstile | several | not bypassable |
| `RATE_LIMITED` | 429 | burst-dependent | pace, back off, rotate, or use the Jina channel |
| `HTTP_ERROR` | 5xx, 403 without a known marker, 202 | ~10 instances | skip |
| `TIMEOUT` / `CONN_ERROR` / `TLS_ERROR` | network level | a few | skip |
| `TINY` | < 900 bytes with no marker | rare | treat as failure |

## Two findings that change the design

1. **`language=all` is a Chinese-quality bug, not a SearXNG limitation.**
   The same node and query returned YouTube/boilerplate with `language=all`
   and Zhihu/Bilibili/university notices with `language=zh-CN`. v6 sends
   `zh-CN` for the ZH channel and `en-US` for the EN channel.

2. **A single exit IP poisons the fleet.** Ten unrelated instances answered
   `429` within seconds of each other, and the same IP (via proxy or "direct",
   because Clash TUN captures both) keeps tripping the limiter. Per-node retry
   does not help; the working levers are pacing, a health cache, and a channel
   with a different egress IP (`r.jina.ai`, which renders the JS gates too).

## Why v5 reported zero

v5 collapsed every non-answer into `[]`. A 429, an Anubis wall and a genuinely
empty result set were indistinguishable, so the only visible symptom was
`effective_results: 0` — which was then documented as "the public fleet is
dead". It was not dead; it was in five different states at once.

## Channel budget (measured)

| Channel | Typical latency | Limits that matter |
|---|---|---|
| direct (JSON) | 0.5-3 s | almost all public instances disable `format=json` |
| direct (HTML) | 0.5-3 s | gated or 429 on most public instances |
| Jina reader | 3-15 s | `x-ratelimit-limit: 20, 20; w=60` → 20 requests/minute |
| self-hosted (`--searxng`) | < 1 s | none; this is the recommended setup |

Because Jina allows 20 requests/minute, a run must stay within roughly
6 nodes x 2 languages, plus one small second wave for a starved language.
