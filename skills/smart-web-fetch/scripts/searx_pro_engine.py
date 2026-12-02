#!/usr/bin/env python3
"""searx_pro_engine.py — multi-node bilingual SearXNG search for agents (v6).

What v6 changes (why this file looks like this)
-----------------------------------------------
v5 assumed a public SearXNG fleet that answers requests. In practice (measured
2026-12-02, 91 instances from searx.space) it does not:

  54/91  answered HTTP 200 with a JS/CAPTCHA challenge wall or an empty page
  10/91  answered 403 with an Anubis proof-of-work challenge
   8/91  answered 5xx / 202 / SSL or connection errors
  ~1/91  answered with parseable results on a first, un-paced request

Three independent defects made v5 report ``effective_results: 0`` with no way to
tell why:

  1. Node selection used only TLS grade + initial latency. It ignored
     ``timing.search.success_percentage`` and ``working_engines`` -- the fields
     searx.space publishes precisely to say "this instance returns nothing".
     The EN bucket ("US/GB issuer") collapsed to ~5 nodes, several of them dead.
  2. A single request was fired per node, with no 429 handling, no retry, no
     pacing and no memory. One shared egress IP (Clash TUN) trips the public
     fleet's per-IP limiter, so a burst marks the whole fleet "broken".
  3. Every non-answer was collapsed into "[]", so challenge walls, 429s and
     genuinely empty results were indistinguishable.

v6 keeps the same CLI contract and the same output keys, and adds:

  * a response taxonomy (classify()) and a per-node health cache with TTL, so a
    run knows what each node did rather than just "0 results";
  * node ranking from searx.space quality signals, with the dead weights removed;
  * two acquisition channels -- direct (JSON first, then HTML, Anubis PoW) and
    the Jina reader proxy (different egress IP, so it survives a fleet-wide
    per-IP 429) -- with automatic escalation when direct is rate-limited;
  * three-plane output discipline: code (this file) / intermediates (--workdir,
    auto-pruned, machine-readable run.json) / deliverable (stdout or --out plus
    a manifest);
  * --doctor (live node census), --self-test (offline, no network).

Usage
-----
  python3 searx_pro_engine.py "<ZH_R1>;<ZH_R2>" "<EN_R1>;<EN_R2>" [options]
  python3 searx_pro_engine.py --doctor
  python3 searx_pro_engine.py --self-test

Exit codes: 0 = results, 2 = ran but degraded/no results, 1 = usage/exception.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlsplit, urlunsplit

import requests

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ENGINE = "searx_pro_engine"
VERSION = 6
SCHEMA = "smart-web-fetch/results/v6"

INSTANCES_URL = "https://searx.space/data/instances.json"
JINA_READER = "https://r.jina.ai/"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_TIMEOUT = 12.0
DEFAULT_MAX_NODES = 8
DEFAULT_TARGET_RESULTS = 15
DEFAULT_CONCURRENCY = 5
DEFAULT_JINA_CONCURRENCY = 3
DEFAULT_DIRECT_BUDGET = 6.0
DEFAULT_HEALTH_TTL = 6 * 3600
RATE_LIMIT_TTL = 600
DEAD_TTL = 3600

ROUND_WEIGHTS = {0: 1.0, 1: 0.8, 2: 0.6}

# ---------------------------------------------------------------------------
# Failure taxonomy
# ---------------------------------------------------------------------------

OK = "OK"
EMPTY = "EMPTY"
GATED = "GATED"          # /search redirected away -> browser gate (Portico / Anubis JS / captcha)
TINY = "TINY"
RATE_LIMITED = "RATE_LIMITED"
TIMEOUT = "TIMEOUT"
CONN_ERROR = "CONN_ERROR"
TLS_ERROR = "TLS_ERROR"
HTTP_ERROR = "HTTP_ERROR"
CHALLENGE_ANUBIS = "CHALLENGE_ANUBIS"
CHALLENGE_CLOUDFLARE = "CHALLENGE_CLOUDFLARE"
CHALLENGE_JS = "CHALLENGE_JS"
CHALLENGE_CAPTCHA = "CHALLENGE_CAPTCHA"
CHALLENGE_OTHER = "CHALLENGE_OTHER"

CHALLENGE_CLASSES = {
    CHALLENGE_ANUBIS,
    CHALLENGE_CLOUDFLARE,
    CHALLENGE_JS,
    CHALLENGE_CAPTCHA,
    CHALLENGE_OTHER,
}

# Ordered: the first matching marker wins, so specific vendors come first.
CHALLENGE_MARKERS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (CHALLENGE_ANUBIS, ("anubis_challenge", "techaro.lol-anubis", "anubis could not load",
                        "making sure you're not a bot", "making sure you&#39;re not a bot")),
    (CHALLENGE_CLOUDFLARE, ("just a moment", "cf-chl", "checking your browser", "__cf_bm")),
    (CHALLENGE_CAPTCHA, ("verifyngo", "cap-widget", "hcaptcha", "recaptcha", "turnstile")),
    (CHALLENGE_JS, ("__substation_", "please enable javascript", "requires javascript",
                    "javascript is required", "verifying your browser")),
    (CHALLENGE_OTHER, ("gandalf", "ddos-guard", "ddos guard", "access denied")),
)

EMPTY_MARKERS = (
    "no results were found",
    "sorry! no results",
    "no results found",
    "no result",
)

DOMAIN_BLACKLIST_PATTERNS = (
    "searx.", "ooglester.com", "searx.be", "searx.work",
    "ononoki.org", "techaro.lol", "paulgo.page", "jina.ai",
)

GOVERNMENT_DOMAIN_PATTERNS = (
    "gouv.fr", "gov.uk", "gov.au", "gov.cn", "gov.jp",
    "gov.tw", "gov.hk", "gov.sg", "service-public.fr",
)

STATIC_EXTENSIONS = frozenset([
    ".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3",
])

PATH_BLACKLIST = (
    "/preferences", "/about", "/donate", "/stats", "/info/",
    "/favicon.ico", "/robots.txt", "/search", "/config",
    "/privacy", "/impressum", "/spenden", "/status", "/support",
    "/contact", "/captcha", "/health", "/metrics",
    "/favicon_proxy", "/image_proxy", "/_static/", "/opensearch",
)

TITLE_BLACKLIST = frozenset({
    "Preferences", "About", "Donate", "Stats", "SearXNG", "Search",
    "Settings", "Help", "Documentation", "Oh noes!", "Anubis", "Go home",
    "Contact instance maintainer", "Impressum", "Privacy policy",
    "Spenden", "Status", "CELPHASE", "Techaro", "cached",
})

TITLE_PREFIX_PATTERNS = (
    r"^Image \d+",
    r"^Sorry",
    r"^Internal Server Error",
    r"^No results",
    r"^Page \d+ of",
    r"^Search results? for",
    r"^SearXNG\s*[-–|—]",
)
_TITLE_PREFIX_RE = re.compile("|".join(TITLE_PREFIX_PATTERNS), re.IGNORECASE)

# Filled by discover_nodes(): a SearXNG instance is never a search *result*.
_INSTANCE_HOSTS: set = set()

ERROR_TITLE_KEYWORDS = (
    "no results", "sorry", "internal server error", "captcha", "suspended",
    "blocked", "access denied", "error 403", "error 404", "error 500",
    "too many requests", "rate limit", "service unavailable",
)

STOP_WORDS = frozenset("""
a an and are as at be by for from has have in into is it its of on or that the
this to was were will with 的 和 与 及 了 在 是 有 等 这 那 我 你 他 她 它
""".split())

TRACKING_PARAM_RE = re.compile(
    r"^(utm_|ref$|ref_src|ref_url|fbclid|gclid|mc_cid|mc_eid|spm|share_|from$|src$)",
    re.IGNORECASE,
)

CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]{2,}")
LATIN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._+#-]{1,}")


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def _iso(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else _now(), timezone.utc).isoformat(timespec="seconds")


def _sha(text: str, n: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def _requests_version() -> str:
    try:
        from importlib.metadata import version
        return version("requests")
    except Exception:  # pragma: no cover - metadata always present in practice
        return getattr(requests, "__version__", "unknown")


def canonical_url(url: str) -> str:
    """Stable dedupe key: drop tracking params, fragments, www, trailing slash."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path.rstrip("/") or "/"
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not TRACKING_PARAM_RE.match(k)]
    query.sort()
    return urlunsplit(("https", host, path, urlencode(query), ""))


def _host(url: str) -> str:
    return (urlsplit(url).netloc or "").lower()


def _clean_title(raw: str) -> str:
    text = re.sub(r"<[^>]+>", "", raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _looks_like_breadcrumb(title: str, url: str) -> bool:
    """Jina/SearXNG breadcrumbs look like 'example.com › path' or repeat the URL."""
    if not title:
        return True
    t = title.strip().lower()
    if t.startswith(("http://", "https://")):
        return True
    if " › " in title and len(title) < 90:
        return True
    if t in {"cached", "web archive", "read more", "source"}:
        return True
    return False


# ---------------------------------------------------------------------------
# Response classification
# ---------------------------------------------------------------------------

def classify(status: int, body: str, n_results: int = 0) -> str:
    """Map one HTTP response onto the failure taxonomy."""
    low = (body or "")[:8000].lower()

    # Parsed results are proof of success: challenge markers in a footer, a result
    # title or a JS bundle must not override that.
    if n_results > 0:
        return OK

    for cls, markers in CHALLENGE_MARKERS:
        if any(m in low for m in markers):
            return cls

    if status == 429:
        return RATE_LIMITED
    if status in (301, 302, 303, 307, 308):
        return HTTP_ERROR  # caller is expected to follow redirects first
    if status >= 500:
        return HTTP_ERROR
    if status in (401, 403):
        return HTTP_ERROR
    if status != 200:
        return HTTP_ERROR
    if n_results > 0:
        return OK
    if any(m in low for m in EMPTY_MARKERS):
        return EMPTY
    if len(body.strip()) < 900:
        return TINY
    return EMPTY


# ---------------------------------------------------------------------------
# Anubis proof-of-work
# ---------------------------------------------------------------------------

def solve_pow(random_data: str, difficulty: int, max_iterations: int = 10_000_000) -> Tuple[int, str]:
    """SHA256(randomData_hex_string + str(nonce)) with `difficulty` leading zeros."""
    target = "0" * max(1, difficulty)
    nonce = 0
    while nonce < max_iterations:
        digest = hashlib.sha256((random_data + str(nonce)).encode()).hexdigest()
        if digest.startswith(target):
            return nonce, digest
        nonce += 1
    raise RuntimeError("PoW solve exceeded iteration budget")


class CookieJar:
    """Auth cookies per origin, shared across a run (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, Tuple[Dict[str, str], float]] = {}

    def get(self, origin: str) -> Optional[Dict[str, str]]:
        with self._lock:
            entry = self._data.get(origin)
            if entry and entry[1] > _now():
                return dict(entry[0])
        return None

    def put(self, origin: str, cookies: Dict[str, str], ttl: float) -> None:
        if not cookies:
            return
        with self._lock:
            self._data[origin] = (dict(cookies), _now() + ttl)


_ANUBIS_JAR = CookieJar()


def _apply_cookies(session: requests.Session, origin: str, cookies: Dict[str, str]) -> None:
    host = urlsplit(origin).hostname or ""
    for name, value in cookies.items():
        session.cookies.set(name, value, domain=host, path="/")


def anubis_bypass(session: requests.Session, url: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """Return 'not_needed' | 'solved' | 'blocked' | 'failed'.

    v5 returned False when the *post-bypass* request answered 429, which is not a
    bypass failure: the auth cookie was already issued. v6 checks for the cookie
    and does not follow the redirect (following it re-triggers the rate limiter
    inside the same request).
    """
    p = urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}"

    cached = _ANUBIS_JAR.get(origin)
    if cached:
        _apply_cookies(session, origin, cached)
        return "solved"

    try:
        resp = session.get(url, timeout=timeout, allow_redirects=False)
    except requests.RequestException:
        return "failed"

    if resp.status_code in (301, 302, 303, 307, 308):
        location = resp.headers.get("location", "")
        if location:
            try:
                resp = session.get(urljoin(url, location), timeout=timeout, allow_redirects=False)
            except requests.RequestException:
                return "failed"

    body = resp.text or ""
    if "anubis_challenge" not in body:
        # Not Anubis. Could still be another wall; the caller classifies that.
        return "not_needed"

    match = re.search(
        r'<script id="anubis_challenge" type="application/json">(.*?)</script>',
        body, re.DOTALL,
    )
    if not match:
        return "failed"
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return "failed"

    challenge = payload.get("challenge") if isinstance(payload, dict) else None
    if not challenge:
        return "blocked"  # Anubis in block mode: no PoW to solve

    random_data = challenge.get("randomData") or ""
    challenge_id = challenge.get("id") or ""
    difficulty = int(challenge.get("difficulty") or 4)
    if not random_data or not challenge_id:
        return "blocked"

    started = time.time()
    try:
        nonce, digest = solve_pow(random_data, difficulty)
    except RuntimeError:
        return "failed"
    elapsed_ms = max(1, int((time.time() - started) * 1000))

    pass_url = f"{origin}/.within.website/x/cmd/anubis/api/pass-challenge"
    params = {
        "id": challenge_id,
        "response": digest,
        "nonce": str(nonce),
        "redir": url,
        "elapsedTime": str(elapsed_ms),
    }
    try:
        solved = session.get(pass_url, params=params, timeout=timeout, allow_redirects=False)
    except requests.RequestException:
        return "failed"

    auth = {c.name: c.value for c in session.cookies
            if "anubis" in c.name.lower() and c.value}
    if solved.status_code in (200, 204, 301, 302, 303, 307, 308) and auth:
        _ANUBIS_JAR.put(origin, auth, ttl=1800)
        return "solved"
    if auth:
        # Cookie issued even though the endpoint answered 429/500: usable.
        _ANUBIS_JAR.put(origin, auth, ttl=1800)
        return "solved"
    return "failed"


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

def parse_html_results(html_text: str, allow_gov: bool = False) -> List[Dict[str, str]]:
    """Extract results from a SearXNG results page (simple theme)."""
    results: List[Dict[str, str]] = []
    article_re = re.compile(
        r'<article[^>]*class="[^"]*\bresult\b[^"]*"[^>]*>(.*?)</article>',
        re.DOTALL | re.IGNORECASE,
    )

    for article_match in article_re.finditer(html_text):
        article = article_match.group(1)
        h3 = re.search(
            r'<h3[^>]*>\s*<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            article, re.DOTALL,
        )
        if h3:
            url, title = h3.group(1).strip(), _clean_title(h3.group(2))
        else:
            fallback = re.search(r'<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', article, re.DOTALL)
            if not fallback:
                continue
            url, title = fallback.group(1).strip(), _clean_title(fallback.group(2))

        snippet_match = re.search(
            r'<p[^>]*class="[^"]*content[^"]*"[^>]*>(.*?)</p>', article, re.DOTALL)
        snippet = _clean_title(snippet_match.group(1)) if snippet_match else ""

        if _is_noise(url, title, allow_gov):
            continue
        results.append({"title": title, "url": url, "snippet": snippet})

    if results:
        return results

    # Generic fallback: some themes/forks drop <article>.
    for m in re.finditer(
            r'<a[^>]*class="[^"]*url_header[^"]*"[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            html_text, re.DOTALL):
        url, title = m.group(1).strip(), _clean_title(m.group(2))
        if _is_noise(url, title, allow_gov):
            continue
        results.append({"title": title, "url": url, "snippet": ""})
    return results


def parse_json_results(payload: dict, allow_gov: bool = False) -> List[Dict[str, str]]:
    results = []
    for item in (payload or {}).get("results") or []:
        url = (item.get("url") or "").strip()
        title = _clean_title(item.get("title") or "")
        if not url or not title or _is_noise(url, title, allow_gov):
            continue
        results.append({"title": title, "url": url, "snippet": _clean_title(item.get("content") or "")})
    return results


def parse_markdown_results(md_text: str, allow_gov: bool = False) -> List[Dict[str, str]]:
    """Parse the Jina reader output of a SearXNG page.

    Jina renders each hit as::

        [https://site › path](https://site/path)          <- breadcrumb, not a title
        ### [Real page title](https://site/path)          <- heading, the good title
        snippet text
        engine-name
        [cached](https://web.archive.org/...)

    v5 emitted the breadcrumb as the title and kept "cached" links, which polluted
    the consensus counts. v6 prefers headings and drops archive links.
    """
    best: Dict[str, Dict[str, str]] = {}
    best_rank: Dict[str, int] = {}

    def consider(title: str, url: str, snippet: str, rank: int) -> None:
        if not url.lower().startswith(("http://", "https://")):
            return
        if "web.archive.org/web/" in url or "jina.ai" in _host(url):
            return
        if _looks_like_breadcrumb(title, url) or _is_noise(url, title, allow_gov):
            return
        key = canonical_url(url)
        if key not in best or rank > best_rank[key]:
            best[key] = {"title": title, "url": url, "snippet": snippet}
            best_rank[key] = rank

    # Pass 1: headings (best titles).
    heading_re = re.compile(r'^#{1,4}\s*\[([^\]]+)\]\((https?://[^)\s]+)\)', re.MULTILINE)
    for m in heading_re.finditer(md_text):
        consider(_clean_title(m.group(1)), m.group(2), _snippet_after(md_text, m.end()), 3)

    # Pass 2: bare links (breadcrumbs and plain entries).
    link_re = re.compile(r'(?<!!)\[([^\]]{2,200})\]\((https?://[^)\s]+)\)')
    for m in link_re.finditer(md_text):
        consider(_clean_title(m.group(1)), m.group(2), "", 1)

    out = []
    for item in best.values():
        out.append(item)
    return out


def _snippet_after(text: str, offset: int, limit: int = 320) -> str:
    tail = text[offset:offset + limit]
    lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
    return " ".join(lines[:2])[:280]


def _is_noise(url: str, title: str, allow_gov: bool = False) -> bool:
    if not title or len(title) < 3 or title.isdigit():
        return True
    if title in TITLE_BLACKLIST:
        return True
    if _TITLE_PREFIX_RE.search(title):
        return True
    low_title = title.lower()
    if any(kw in low_title for kw in ERROR_TITLE_KEYWORDS):
        return True
    if title.count("›") >= 2 or title.count("|") >= 3:
        return True

    host = _host(url)
    if host in _INSTANCE_HOSTS:
        return True
    if any(pat in host for pat in DOMAIN_BLACKLIST_PATTERNS):
        return True
    if "searx" in host:
        return True
    parsed = urlsplit(url)
    if any(parsed.path.lower().endswith(ext) for ext in STATIC_EXTENSIONS):
        return True
    if any(parsed.path.startswith(p) for p in PATH_BLACKLIST):
        return True
    if not allow_gov and any(pat in host for pat in GOVERNMENT_DOMAIN_PATTERNS):
        return True
    return False


# ---------------------------------------------------------------------------
# Relevance filter (CJK-aware)
# ---------------------------------------------------------------------------

def extract_terms(text: str) -> List[str]:
    """Latin tokens + CJK n-grams.

    v5 split on whitespace only, so a Chinese phrase became one long token that
    had to appear verbatim in a title -- the reason ZH runs always returned 0.
    """
    terms: List[str] = []
    seen = set()
    low = (text or "").lower()

    for token in LATIN_TOKEN_RE.findall(low):
        if len(token) < 2 or token in STOP_WORDS or token.isdigit():
            continue
        if token not in seen:
            seen.add(token)
            terms.append(token)

    for run in CJK_RUN_RE.findall(low):
        for n in (2, 3):
            for i in range(len(run) - n + 1):
                gram = run[i:i + n]
                if gram in STOP_WORDS or gram in seen:
                    continue
                seen.add(gram)
                terms.append(gram)
    return terms


def relevance_score(title: str, url: str, terms: Sequence[str]) -> int:
    hay = f"{title} {url}".lower()
    score = 0
    for term in terms:
        if term in hay:
            score += 2 if len(term) >= 4 else 1
    return score


# ---------------------------------------------------------------------------
# Node discovery and health
# ---------------------------------------------------------------------------

@dataclass
class FetchOutcome:
    results: List[Dict[str, str]] = field(default_factory=list)
    cls: str = OK
    detail: str = ""
    json_supported: Optional[bool] = None
    http_status: Optional[int] = None
    ms: int = 0


def build_session(proxy: Optional[str] = None) -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    })
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    return session


def _quality(report: dict) -> float:
    """Score an instance from searx.space metadata."""
    timing = report.get("timing") or {}
    search = timing.get("search") or {}
    initial = ((timing.get("initial") or {}).get("all") or {}).get("value")

    score = 0.0
    success = search.get("success_percentage")
    if success is not None:
        score += float(success) * 0.5          # 0..50, the strongest signal
    engines = search.get("working_engines")
    if engines:
        score += min(float(engines), 10.0) * 2.0  # 0..20
    if initial is not None:
        score += max(0.0, 5.0 - float(initial)) * 2.0  # 0..10
    grade = (report.get("tls") or {}).get("grade")
    score += {"A+": 5.0, "A": 4.0}.get(grade or "", 0.0)
    return round(score, 2)


def discover_nodes(session: requests.Session, timeout: float = 15.0) -> List[Dict]:
    """Fetch the instance list and return usable candidates, best first."""
    try:
        payload = session.get(INSTANCES_URL, timeout=timeout).json()
    except Exception:
        return []

    candidates = []
    for url, report in (payload.get("instances") or {}).items():
        if not isinstance(report, dict):
            continue
        if report.get("network_type") == "tor":
            continue
        http = report.get("http") or {}
        if http.get("status_code") != 200:
            continue
        grade = (report.get("tls") or {}).get("grade")
        if grade in ("B", "C", "D", "E", "F"):
            continue
        if not url.endswith("/"):
            url += "/"
        candidates.append({
            "url": url,
            "quality": _quality(report),
            "search_success_pct": ((report.get("timing") or {}).get("search") or {}).get("success_percentage"),
            "working_engines": ((report.get("timing") or {}).get("search") or {}).get("working_engines"),
            "init_s": (((report.get("timing") or {}).get("initial") or {}).get("all") or {}).get("value"),
            "tls": grade,
            "version": report.get("version"),
        })

    candidates.sort(key=lambda c: c["quality"], reverse=True)
    _INSTANCE_HOSTS.update(_host(c["url"]) for c in candidates)
    return candidates


def health_path() -> Path:
    override = os.environ.get("SWF_HEALTH_FILE")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser()
    return base / "smart-web-fetch" / "nodes.json"


def load_health(path: Path) -> Dict:
    try:
        data = json.loads(path.read_text())
        if isinstance(data, dict) and isinstance(data.get("nodes"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"updated_at": None, "nodes": {}}


def save_health(path: Path, health: Dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(health, indent=1, ensure_ascii=False))
    tmp.replace(path)


def _health_ttl(cls: str) -> float:
    if cls == RATE_LIMITED:
        return RATE_LIMIT_TTL
    if cls in (TIMEOUT, CONN_ERROR, TLS_ERROR, HTTP_ERROR):
        return DEAD_TTL
    if cls in CHALLENGE_CLASSES:
        return DEFAULT_HEALTH_TTL
    return DEFAULT_HEALTH_TTL


def _health_fresh(entry: Dict, now: float) -> bool:
    checked = entry.get("checked_at") or 0
    return (now - checked) < _health_ttl(entry.get("cls", ""))


def rank_nodes(candidates: List[Dict], health: Dict, limit: int, now: Optional[float] = None) -> List[Dict]:
    """Keep searx.space order, but demote nodes whose cached state says 'don't bother'."""
    now = now or _now()
    known = health.get("nodes") or {}
    fresh, stale = [], []
    for cand in candidates:
        entry = known.get(cand["url"])
        if entry and _health_fresh(entry, now):
            cand = dict(cand, health=entry.get("cls"), health_at=entry.get("checked_at"),
                        json_supported=entry.get("json_supported"))
            if entry.get("cls") in (OK, EMPTY):
                fresh.append(cand)
            elif entry.get("cls") in CHALLENGE_CLASSES:
                stale.append(cand)   # worth one try: Anubis may now solve
            # RATE_LIMITED / dead: skipped while fresh
        else:
            fresh.append(dict(cand, health=None))
    ordered = fresh + stale
    return ordered[:max(0, limit)]


# ---------------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------------

def _drop_self_links(results: List[Dict[str, str]], node: str) -> List[Dict[str, str]]:
    """A SearXNG homepage lists sibling instances; those are not search results."""
    node_host = _host(node)
    return [r for r in results if _host(r["url"]) != node_host]


def _final_url_from_jina(body: str) -> Optional[str]:
    match = re.search(r'^Final URL:\s*(\S+)\s*$', body[:4000], re.MULTILINE)
    return match.group(1) if match else None


def fetch_direct(node: str, query: str, language: str, cfg: "Config") -> FetchOutcome:
    started = _now()
    session = build_session(cfg.proxy)
    search_url = f"{node}search?{urlencode({'q': query, 'language': language})}"

    state = anubis_bypass(session, search_url, timeout=cfg.timeout)
    if state in ("blocked", "failed"):
        return FetchOutcome(cls=CHALLENGE_ANUBIS, detail=f"anubis:{state}",
                            ms=int((_now() - started) * 1000))

    # JSON first (cheap, exact); remember the answer per node.
    json_supported = None
    if cfg.json_mode != "never":
        try:
            rj = session.get(node + "search",
                             params={"q": query, "language": language, "format": "json"},
                             timeout=cfg.timeout)
            body = rj.text or ""
            if rj.status_code == 200 and body.lstrip().startswith("{"):
                json_supported = True
                parsed = _drop_self_links(parse_json_results(rj.json(), allow_gov=cfg.allow_gov), node)
                cls = classify(200, body, len(parsed))
                if parsed:
                    return FetchOutcome(parsed, OK, "json", True, rj.status_code,
                                        int((_now() - started) * 1000))
                if cls in CHALLENGE_CLASSES or cls == RATE_LIMITED:
                    return FetchOutcome(cls=cls, detail="json", json_supported=True,
                                        http_status=rj.status_code,
                                        ms=int((_now() - started) * 1000))
            else:
                cls = classify(rj.status_code, body)
                if cls == RATE_LIMITED:
                    return FetchOutcome(cls=RATE_LIMITED, detail="json", json_supported=False,
                                        http_status=rj.status_code,
                                        ms=int((_now() - started) * 1000))
                json_supported = False if rj.status_code == 200 else None
        except requests.RequestException as exc:
            return FetchOutcome(cls=_exc_class(exc), detail=f"json:{type(exc).__name__}",
                                ms=int((_now() - started) * 1000))

    try:
        response = session.get(node + "search", params={"q": query, "language": language},
                               timeout=cfg.timeout)
    except requests.RequestException as exc:
        return FetchOutcome(cls=_exc_class(exc), detail=type(exc).__name__,
                            json_supported=json_supported,
                            ms=int((_now() - started) * 1000))

    body = response.text or ""
    if response.status_code in (200, 301, 302, 303, 307, 308) and "q=" not in (response.url or ""):
        return FetchOutcome(cls=GATED, detail="search_redirected_home", json_supported=json_supported,
                            http_status=response.status_code,
                            ms=int((_now() - started) * 1000))
    parsed = _drop_self_links(parse_html_results(body, allow_gov=cfg.allow_gov), node) \
        if response.status_code == 200 else []
    cls = classify(response.status_code, body, len(parsed))
    return FetchOutcome(parsed, cls, "html", json_supported, response.status_code,
                        int((_now() - started) * 1000))


def fetch_jina(node: str, query: str, language: str, cfg: "Config") -> FetchOutcome:
    """Read the same node through r.jina.ai -- different egress IP, survives per-IP 429."""
    started = _now()
    target = f"{node}search?{urlencode({'q': query, 'language': language})}"
    session = build_session(cfg.proxy)
    try:
        response = session.get(JINA_READER + target, timeout=max(cfg.timeout, 30.0))
    except requests.RequestException as exc:
        return FetchOutcome(cls=_exc_class(exc), detail=f"jina:{type(exc).__name__}",
                            ms=int((_now() - started) * 1000))

    body = response.text or ""
    if response.status_code == 429:
        return FetchOutcome(cls=RATE_LIMITED, detail="jina",
                            http_status=429, ms=int((_now() - started) * 1000))
    final_url = _final_url_from_jina(body)
    if response.status_code == 200 and final_url and "q=" not in final_url:
        # The instance bounced /search -> / ; its homepage is a list of instances.
        return FetchOutcome(cls=GATED, detail="search_redirected_home",
                            http_status=200, ms=int((_now() - started) * 1000))
    parsed = _drop_self_links(parse_markdown_results(body, allow_gov=cfg.allow_gov), node) \
        if response.status_code == 200 else []
    cls = classify(response.status_code, body, len(parsed))
    return FetchOutcome(parsed, cls, "jina", None, response.status_code,
                        int((_now() - started) * 1000))


def _exc_class(exc: Exception) -> str:
    if isinstance(exc, (requests.Timeout,)):
        return TIMEOUT
    if isinstance(exc, requests.exceptions.SSLError):
        return TLS_ERROR
    return CONN_ERROR


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

@dataclass
class Config:
    zh: str = ""
    en: str = ""
    timeout: float = DEFAULT_TIMEOUT
    max_nodes: int = DEFAULT_MAX_NODES
    target_results: int = DEFAULT_TARGET_RESULTS
    concurrency: int = DEFAULT_CONCURRENCY
    jina_concurrency: int = DEFAULT_JINA_CONCURRENCY
    json_mode: str = "auto"          # auto | always | never
    allow_gov: bool = False
    filter_results: bool = True
    min_relevance: int = 2
    channels: Tuple[str, ...] = ("direct", "jina")
    proxy: Optional[str] = None
    workdir: Optional[Path] = None
    out: Optional[Path] = None
    keep_raw: bool = False
    no_cache: bool = False
    verbose: bool = False
    searxng_url: Optional[str] = None
    lang_zh: str = "zh-CN"
    lang_en: str = "en-US"
    direct_budget: float = DEFAULT_DIRECT_BUDGET
    run_id: str = ""


def _rounds(text: str) -> List[str]:
    return [part.strip() for part in (text or "").split(";") if part.strip()]


def _log(cfg: Config, message: str) -> None:
    if cfg.verbose:
        print(f"[swf] {message}", file=sys.stderr, flush=True)


def run_search(cfg: Config) -> Dict:
    started = _now()

    def direct_elapsed() -> float:
        return _now() - started

    run_id = cfg.run_id or f"{datetime.now().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    workdir = Path(cfg.workdir or Path(tempfile.gettempdir()) / "smart-web-fetch" / run_id)
    workdir.mkdir(parents=True, exist_ok=True)

    zh_rounds, en_rounds = _rounds(cfg.zh), _rounds(cfg.en)
    rounds = max(len(zh_rounds), len(en_rounds))
    zh_rounds += [""] * (rounds - len(zh_rounds))
    en_rounds += [""] * (rounds - len(en_rounds))
    if rounds == 0:
        raise ValueError("no query rounds given")

    terms = extract_terms(" ".join(zh_rounds + en_rounds)) if cfg.filter_results else []

    discovery_session = build_session(cfg.proxy)
    if cfg.searxng_url:
        pool = [{"url": cfg.searxng_url.rstrip("/") + "/", "quality": 999, "health": OK}]
        _log(cfg, f"using self-hosted instance {cfg.searxng_url}")
    else:
        candidates = discover_nodes(discovery_session)
        if not candidates:
            # Offline / searx.space down: keep a small, explicit seed set.
            candidates = [{"url": u, "quality": 0.0, "health": None} for u in (
                "https://searx.be/", "https://priv.au/", "https://search.inetol.net/",
                "https://kantan.cat/", "https://searx.tiekoetter.com/",
            )]
        health = {"nodes": {}} if cfg.no_cache else load_health(health_path())
        pool = rank_nodes(candidates, health, cfg.max_nodes)
        _log(cfg, f"{len(candidates)} candidates -> {len(pool)} nodes "
                  f"(health file {'ignored' if cfg.no_cache else health_path()})")

    node_state: Dict[str, Dict] = {}
    collected: Dict[str, Dict] = {}
    events: List[Dict] = []
    rate_limited = 0
    attempts = 0

    lang_yield: Dict[str, int] = {}

    def record(node: str, query: str, language: str, weight: float, outcome: FetchOutcome, channel: str) -> None:
        nonlocal rate_limited, attempts
        attempts += 1
        if outcome.results:
            lang_yield[language] = lang_yield.get(language, 0) + len(outcome.results)
        node_state.setdefault(node, {"attempts": 0, "ok": 0, "last_cls": None,
                                     "json_supported": None})
        state = node_state[node]
        state["attempts"] += 1
        state["last_cls"] = outcome.cls
        if outcome.json_supported is not None:
            state["json_supported"] = outcome.json_supported
        if outcome.cls == OK:
            state["ok"] += 1
        if outcome.cls == RATE_LIMITED:
            rate_limited += 1
        events.append({
            "node": node, "query": query, "lang": language, "channel": channel,
            "cls": outcome.cls, "n": len(outcome.results), "ms": outcome.ms,
            "detail": outcome.detail, "http": outcome.http_status,
        })
        for idx, res in enumerate(outcome.results):
            key = canonical_url(res["url"])
            score = weight * (1.0 / (idx + 10))
            entry = collected.get(key)
            lang = "zh" if language == cfg.lang_zh else "en"
            if entry is None:
                collected[key] = {
                    "title": res["title"],
                    "url": res["url"],
                    "hits": 1,
                    "score": score,
                    "lang": lang,
                    "jina_url": JINA_READER + res["url"],
                    "_nodes": {node},
                }
            else:
                entry["score"] += score + 1.5
                if node in entry["_nodes"]:
                    continue
                entry["_nodes"].add(node)
                entry["hits"] += 1
                if len(res["title"]) > len(entry["title"]) and not _looks_like_breadcrumb(res["title"], res["url"]):
                    entry["title"] = res["title"]

    def run_direct_round(round_idx: int) -> None:
        base_weight = ROUND_WEIGHTS.get(round_idx, 0.6)
        tasks = []
        for node in pool:
            if node.get("health") == RATE_LIMITED:
                continue
            if en_rounds[round_idx]:
                tasks.append((node["url"], en_rounds[round_idx], cfg.lang_en, base_weight * 1.5))
            if zh_rounds[round_idx]:
                tasks.append((node["url"], zh_rounds[round_idx], cfg.lang_zh, base_weight))
        if not tasks:
            return
        random.shuffle(tasks)
        with ThreadPoolExecutor(max_workers=cfg.concurrency) as executor:
            futures = [executor.submit(fetch_direct, n, q, lang, cfg) for n, q, lang, w in tasks]
            for future, (node, query, language, weight) in zip(futures, tasks):
                try:
                    outcome = future.result()
                except Exception as exc:  # never let one node kill the run
                    outcome = FetchOutcome(cls=CONN_ERROR, detail=f"{type(exc).__name__}")
                record(node, query, language, weight, outcome, "direct")

    def jina_tasks(langs: Sequence[str]) -> List[Tuple[str, str]]:
        tasks: List[Tuple[str, str]] = []
        for lang in langs:
            if lang == cfg.lang_zh and zh_rounds and zh_rounds[0]:
                tasks.append((zh_rounds[0], lang))
            if lang == cfg.lang_en and en_rounds and en_rounds[0]:
                tasks.append((en_rounds[0], lang))
        return tasks

    def run_jina_round(nodes: List[str], langs: Sequence[str]) -> None:
        if not nodes:
            return
        tasks = jina_tasks(langs)
        if not tasks:
            return
        with ThreadPoolExecutor(max_workers=cfg.jina_concurrency) as executor:
            futures = [executor.submit(fetch_jina, node, query, language, cfg)
                       for node in nodes for query, language in tasks]
            pairs = [(node, query, language) for node in nodes for query, language in tasks]
            for future, (n, q, lang) in zip(futures, pairs):
                try:
                    outcome = future.result()
                except Exception as exc:
                    outcome = FetchOutcome(cls=CONN_ERROR, detail=f"{type(exc).__name__}")
                record(n, q, lang, 0.55, outcome, "jina")

    for round_idx in range(rounds):
        if "direct" not in cfg.channels:
            break
        if direct_elapsed() > cfg.direct_budget:
            _log(cfg, f"direct budget ({cfg.direct_budget:.0f}s) spent; skipping round {round_idx + 1}")
            break
        run_direct_round(round_idx)
        if len(collected) >= cfg.target_results and round_idx < rounds - 1:
            break
        # Fleet-wide 429: stop burning the direct channel, escalate to Jina.
        if attempts and rate_limited / attempts >= 0.5 and "jina" in cfg.channels:
            _log(cfg, f"direct channel rate-limited ({rate_limited}/{attempts}); escalating to jina")
            break
        if not any(state["ok"] for state in node_state.values()) and "jina" in cfg.channels:
            _log(cfg, "no node answered directly; escalating to jina")
            break

    if "jina" in cfg.channels and len(collected) < cfg.target_results:
        recent_ok = [n for n, s in node_state.items() if s["ok"]]
        jina_targets = (recent_ok or [n["url"] for n in pool[:6]])[:6]
        run_jina_round(jina_targets, (cfg.lang_zh, cfg.lang_en))
        # A language that produced almost nothing gets a second wave on fresh nodes:
        # ZH and EN coverage differ sharply per instance and per engine set.
        for lang in (cfg.lang_zh, cfg.lang_en):
            if lang_yield.get(lang, 0) < 3 and jina_tasks([lang]) and len(collected) < cfg.target_results:
                extra = [n["url"] for n in pool if n["url"] not in jina_targets][:4]
                if extra:
                    _log(cfg, f"{lang} starved ({lang_yield.get(lang, 0)} hits); second jina wave on {len(extra)} nodes")
                    run_jina_round(extra, (lang,))

    # Rank + filter
    ranked = sorted(collected.values(), key=lambda item: (item["hits"], item["score"]), reverse=True)
    collected_before_filter = len(ranked)
    # A fixed threshold fails both ways: 2 lets "Welcome to Python.org" through a
    # 12-term query, 5 drops the official docs. Scale with the term count instead.
    threshold = max(cfg.min_relevance, min(6, round(len(terms) * 0.3))) if terms else 0
    if cfg.filter_results and terms:
        ranked = [item for item in ranked
                  if relevance_score(item["title"], item["url"], terms) >= threshold]
    ranked = _interleave_by_lang(ranked, cfg.target_results)
    for item in ranked:
        item.pop("_nodes", None)

    failure_summary: Dict[str, int] = {}
    for event in events:
        failure_summary[event["cls"]] = failure_summary.get(event["cls"], 0) + 1

    nodes_ok = sum(1 for s in node_state.values() if s["ok"])
    degraded = not ranked or nodes_ok == 0

    payload = {
        "meta": {
            "schema": SCHEMA,
            "engine": ENGINE,
            "version": VERSION,
            "run_id": run_id,
            "generated_at": _iso(),
            "rounds_configured": rounds,
            "effective_results": len(ranked),
            "collected_before_filter": collected_before_filter,
            "relevance_threshold": threshold,
            "elapsed_sec": round(_now() - started, 1),
            "channels": sorted({e["channel"] for e in events}),
            "attempts": attempts,
            "nodes_tried": len(node_state),
            "nodes_ok": nodes_ok,
            "failure_summary": failure_summary,
            "degraded": degraded,
            "degrade_reasons": _degrade_reasons(ranked, failure_summary),
            "workdir": str(workdir),
        },
        "results": ranked,
    }

    report = {
        "run_id": run_id,
        "started_at": _iso(started),
        "config": {
            "zh": cfg.zh, "en": cfg.en, "max_nodes": cfg.max_nodes,
            "target_results": cfg.target_results, "channels": list(cfg.channels),
            "json_mode": cfg.json_mode, "filter": cfg.filter_results,
            "min_relevance": cfg.min_relevance, "allow_gov": cfg.allow_gov,
            "timeout": cfg.timeout, "proxy": bool(cfg.proxy),
            "searxng_url": cfg.searxng_url,
        },
        "nodes": node_state,
        "events": events if cfg.verbose else events[:200],
        "results": payload["results"],
        "meta": payload["meta"],
    }
    payload["meta"]["report"] = str(workdir / "run.json")

    if cfg.out:
        cfg.out.parent.mkdir(parents=True, exist_ok=True)
        cfg.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    (workdir / "run.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    if cfg.out:
        manifest = {
            "schema": "smart-web-fetch/manifest/v1",
            "artifact": cfg.out.name,
            "sha256": hashlib.sha256(cfg.out.read_bytes()).hexdigest(),
            "command": " ".join(sys.argv),
            "generated_at": payload["meta"]["generated_at"],
            "query_sha256": _sha(f"{cfg.zh}\n{cfg.en}", 64),
            "engine": {"name": ENGINE, "version": VERSION, "sha256": _sha(Path(__file__).read_bytes().decode("utf-8", "replace"), 64)},
            "env": {"python": sys.version.split()[0], "requests": _requests_version(),
                    "proxy_configured": bool(cfg.proxy)},
            "run_report": str(workdir / "run.json"),
        }
        (cfg.out.parent / (cfg.out.name + ".manifest.json")).write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")

    _update_health(node_state)
    return payload



def _interleave_by_lang(items: List[Dict], limit: int) -> List[Dict]:
    """Bilingual alignment: EN results out-score ZH ones, so rank per language
    and alternate. Otherwise a query pair silently degrades into one language."""
    zh = [i for i in items if i.get("lang") == "zh"]
    en = [i for i in items if i.get("lang") != "zh"]
    if not zh or not en:
        return (zh + en)[:limit]
    merged: List[Dict] = []
    while len(merged) < limit and (zh or en):
        if zh:
            merged.append(zh.pop(0))
        if len(merged) < limit and en:
            merged.append(en.pop(0))
    return merged


def _degrade_reasons(ranked: List[Dict], failure_summary: Dict[str, int]) -> List[str]:
    reasons = []
    if not ranked:
        reasons.append("no_results_after_filter")
    if failure_summary.get(RATE_LIMITED):
        reasons.append(f"rate_limited_responses={failure_summary[RATE_LIMITED]}")
    challenge = sum(failure_summary.get(c, 0) for c in CHALLENGE_CLASSES)
    if challenge:
        reasons.append(f"challenge_walls={challenge}")
    return reasons


def _update_health(node_state: Dict[str, Dict]) -> None:
    if not node_state:
        return
    path = health_path()
    health = load_health(path)
    now = _now()
    for node, state in node_state.items():
        cls = OK if state["ok"] else (state["last_cls"] or HTTP_ERROR)
        health["nodes"][node] = {
            "cls": cls,
            "checked_at": now,
            "json_supported": state.get("json_supported"),
            "attempts": state["attempts"],
        }
    health["updated_at"] = now
    try:
        save_health(path, health)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Doctor: live census
# ---------------------------------------------------------------------------

DOCTOR_CANARY = "asyncio taskgroup"
DOCTOR_JSON_CANARY = "searxng"


def doctor(cfg: Config, limit: int = 0, as_json: bool = False) -> Dict:
    session = build_session(cfg.proxy)
    candidates = discover_nodes(session)
    if not candidates:
        raise RuntimeError("searx.space returned no instances")
    pool = candidates[:limit] if limit else candidates

    def probe(cand: Dict) -> Dict:
        node = cand["url"]
        outcome = fetch_direct(node, DOCTOR_CANARY, "all", cfg)
        jina_outcome = None
        if outcome.cls != OK:
            jina_outcome = fetch_jina(node, DOCTOR_CANARY, "all", cfg)
        return {
            "node": node,
            "cls": outcome.cls,
            "detail": outcome.detail,
            "http": outcome.http_status,
            "ms": outcome.ms,
            "results": len(outcome.results),
            "jina_cls": jina_outcome.cls if jina_outcome else None,
            "jina_results": len(jina_outcome.results) if jina_outcome else None,
            "json_supported": outcome.json_supported,
            "quality": cand.get("quality"),
            "search_success_pct": cand.get("search_success_pct"),
            "working_engines": cand.get("working_engines"),
            "version": cand.get("version"),
        }

    started = _now()
    with ThreadPoolExecutor(max_workers=cfg.concurrency) as executor:
        rows = list(executor.map(probe, pool))

    health = {"updated_at": _now(), "nodes": {}}
    for row in rows:
        # A node's effective state is the best channel that answered: reporting the
        # direct result alone marks a Jina-reachable node as dead.
        row["effective"] = OK if row["results"] else (row["jina_cls"] if row["jina_results"] else row["cls"])
        health["nodes"][row["node"]] = {
            "cls": row["effective"],
            "checked_at": _now(),
            "json_supported": row["json_supported"],
        }
    try:
        save_health(health_path(), health)
    except OSError:
        pass

    summary: Dict[str, int] = {}
    for row in rows:
        summary[row["effective"]] = summary.get(row["effective"], 0) + 1

    if as_json:
        print(json.dumps({"meta": {"probed": len(rows), "elapsed_sec": round(_now() - started, 1),
                                   "summary": summary, "health_file": str(health_path())},
                          "nodes": rows}, indent=2, ensure_ascii=False))
    else:
        rows.sort(key=lambda r: (r["results"] == 0, r["jina_results"] or 0, r["quality"] or 0), reverse=True)
        print(f"{'node':42s} {'direct':22s} {'n':>3s} {'jina':22s} {'n':>3s} {'ss%':>5s} {'q':>6s}")
        for row in rows:
            print(f"{row['node']:42s} {row['cls']:22s} {row['results']:3d} "
                  f"{(row['jina_cls'] or '-'):22s} {(row['jina_results'] if row['jina_results'] is not None else -1):3d} "
                  f"{str(row['search_success_pct']):>5s} {row['quality']:6.1f}")
        print(f"\nprobed {len(rows)} in {_now() - started:.1f}s; summary={summary}")
        print(f"health cache -> {health_path()}")

    return {"meta": {"probed": len(rows), "summary": summary}, "nodes": rows}


# ---------------------------------------------------------------------------
# Self-test (offline)
# ---------------------------------------------------------------------------

HTML_FIXTURE = """
<article class="result result-default">
  <div class="result_inner">
    <a class="url_header" href="https://example.com/a">example.com › a</a>
    <h3><a href="https://example.com/a">Asyncio TaskGroup explained</a></h3>
  </div>
  <p class="content">Structured concurrency in Python 3.11.</p>
</article>
<article class="result result-default">
  <div class="result_inner"><h3><a href="https://docs.python.org/3/library/asyncio.html">asyncio — Asynchronous I/O</a></h3></div>
</article>
"""

MD_FIXTURE = """
[https://example.com › a](https://example.com/a)
### [Asyncio TaskGroup explained](https://example.com/a)

snippet here

[cached](https://web.archive.org/web/https://example.com/a)
"""


def self_test() -> int:
    failures = []

    def check(name: str, condition: bool) -> None:
        if not condition:
            failures.append(name)

    check("canonical strips utm", canonical_url("https://www.Example.com/a/?utm_source=x#frag") == "https://example.com/a")
    check("canonical sorts query", canonical_url("https://e.com/p?b=2&a=1") == "https://e.com/p?a=1&b=2")

    terms = extract_terms("研究生选导师注意事项 asyncio")
    check("cjk bigrams", "研究" in terms and "导师" in terms)
    check("latin token", "asyncio" in terms)

    html_results = parse_html_results(HTML_FIXTURE)
    check("html parses h3", len(html_results) == 2 and html_results[0]["title"] == "Asyncio TaskGroup explained")
    check("html keeps snippet", "Structured concurrency" in html_results[0]["snippet"])

    md_results = parse_markdown_results(MD_FIXTURE)
    check("md prefers heading title", len(md_results) == 1 and md_results[0]["title"] == "Asyncio TaskGroup explained")
    check("md drops archive link", all("web.archive.org" not in r["url"] for r in md_results))

    check("classify 429", classify(429, "Too Many Requests") == RATE_LIMITED)
    check("classify anubis", classify(403, '<script id="anubis_challenge">') == CHALLENGE_ANUBIS)
    check("classify cloudflare", classify(200, "Just a moment...") == CHALLENGE_CLOUDFLARE)
    check("classify empty", classify(200, "Sorry! no results were found", 0) == EMPTY)
    check("classify ok", classify(200, "x" * 1000, 3) == OK)

    nonce, digest = solve_pow("abc", 1)
    check("pow valid", digest.startswith("0") and digest == hashlib.sha256(f"abc{nonce}".encode()).hexdigest())

    check("relevance zh", relevance_score("研究生选导师的注意事项", "https://x.cn/a", terms) >= 2)
    check("noise gov filter", _is_noise("https://www.gov.cn/a", "国务院通知") is True)
    check("gov allowed", _is_noise("https://www.gov.cn/a", "国务院通知", allow_gov=True) is False)

    if failures:
        print("SELF-TEST FAILED: " + ", ".join(failures), file=sys.stderr)
        return 1
    print(f"SELF-TEST OK ({VERSION})")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="searx_pro_engine.py",
        description="Multi-node bilingual SearXNG search with a failure taxonomy.",
    )
    parser.add_argument("zh", nargs="?", default="", help="Chinese query, rounds split by ';'")
    parser.add_argument("en", nargs="?", default="", help="English query, rounds split by ';'")
    parser.add_argument("--doctor", action="store_true", help="probe the fleet, write the health cache, print a table")
    parser.add_argument("--doctor-limit", type=int, default=0, help="probe only the N best candidates (0 = all)")
    parser.add_argument("--self-test", action="store_true", help="run offline unit checks and exit")
    parser.add_argument("--out", type=Path, help="write the deliverable JSON here (plus .manifest.json)")
    parser.add_argument("--workdir", type=Path, help="intermediate dir for run.json (default: $TMPDIR/smart-web-fetch/<run-id>)")
    parser.add_argument("--max-nodes", type=int, default=DEFAULT_MAX_NODES)
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET_RESULTS, help="stop once N results are collected")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--channels", default="direct,jina", help="comma list: direct,jina")
    parser.add_argument("--json-mode", choices=("auto", "always", "never"), default="auto")
    parser.add_argument("--allow-gov", action="store_true", help="do not drop government domains")
    parser.add_argument("--no-filter", dest="filter_results", action="store_false", help="disable the relevance filter")
    parser.add_argument("--min-relevance", type=int, default=2)
    parser.add_argument("--proxy", help="explicit HTTP(S) proxy for this run")
    parser.add_argument("--direct-budget", type=float, default=DEFAULT_DIRECT_BUDGET,
                        help="seconds to spend on direct nodes before escalating to Jina")
    parser.add_argument("--searxng", dest="searxng_url", help="use one instance (self-hosted), skip discovery")
    parser.add_argument("--lang-zh", default="zh-CN", help="SearXNG language for the ZH channel (default zh-CN)")
    parser.add_argument("--lang-en", default="en-US", help="SearXNG language for the EN channel (default en-US)")
    parser.add_argument("--no-cache", action="store_true", help="ignore the node health cache")
    parser.add_argument("--keep-raw", action="store_true", help="reserved: keep raw bodies in the workdir")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def config_from_args(args: argparse.Namespace) -> Config:
    channels = tuple(c.strip() for c in (args.channels or "").split(",") if c.strip())
    proxy = args.proxy or os.environ.get("SWF_PROXY") or None
    return Config(
        zh=args.zh or "",
        en=args.en or "",
        timeout=args.timeout,
        direct_budget=args.direct_budget,
        max_nodes=args.max_nodes,
        target_results=args.target,
        concurrency=max(1, args.concurrency),
        json_mode=args.json_mode,
        allow_gov=args.allow_gov,
        filter_results=args.filter_results,
        min_relevance=args.min_relevance,
        channels=channels or ("direct",),
        proxy=proxy,
        workdir=args.workdir,
        out=args.out,
        keep_raw=args.keep_raw,
        no_cache=args.no_cache,
        verbose=args.verbose,
        searxng_url=args.searxng_url or os.environ.get("SEARXNG_URL") or None,
        lang_zh=args.lang_zh,
        lang_en=args.lang_en,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.self_test:
        return self_test()

    cfg = config_from_args(args)

    if args.doctor:
        try:
            doctor(cfg, limit=args.doctor_limit, as_json=args.verbose)
        except Exception as exc:
            print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
            return 1
        return 0

    if not (cfg.zh or cfg.en):
        build_parser().print_help(sys.stderr)
        return 1

    try:
        payload = run_search(cfg)
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 1

    if not args.out:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0 if payload["results"] else 2


if __name__ == "__main__":
    sys.exit(main())
