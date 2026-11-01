"""
searx_pro_engine.py v5
Multi-round distributed SearX search with Anubis PoW bypass and HTML fallback.

v5 changes:
- Integrated Anubis (TecharoHQ/anubis) Proof-of-Work challenge solver
- Direct SearX fetch with Anubis bypass (no longer relies solely on Jina proxy)
- HTML result parser for instances where JSON format is disabled
- Per-domain cookie caching with TTL to avoid re-solving challenges
- Fallback chain: Direct+Anubis → Jina proxy → skip node

Usage:
  python3 searx_pro_engine.py "<ZH_R1>;<ZH_R2>;<ZH_R3>" "<EN_R1>;<EN_R2>;<EN_R3>"
"""
import hashlib
import json
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse, quote_plus

import requests

# ============================================================
# Noise filter configuration
# ============================================================

DOMAIN_BLACKLIST_PATTERNS = [
    "searx.", "ooglester.com", "searx.be", "searx.work",
    "ononoki.org", "techaro.lol", "paulgo.page",
]

GOVERNMENT_DOMAIN_PATTERNS = [
    "gouv.fr", "gov.uk", "gov.au", "gov.cn", "gov.jp",
    "gov.tw", "gov.hk", "gov.sg", "service-public.fr",
]

STATIC_EXTENSIONS = frozenset([
    ".webp", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot", ".mp4"
])

PATH_BLACKLIST = [
    "/preferences", "/about", "/donate", "/stats", "/info/",
    "/favicon.ico", "/robots.txt", "/search", "/config",
    "/privacy", "/impressum", "/spenden", "/status", "/support",
    "/contact", "/captcha", "/health", "/metrics"
]

TITLE_BLACKLIST = {
    "Preferences", "About", "Donate", "Stats", "SearXNG",
    "Search", "Settings", "Help", "Documentation",
    "Oh noes!", "Anubis", "Go home",
    "Contact instance maintainer", "Impressum", "Privacy policy",
    "Spenden", "Status", "CELPHASE", "Techaro"
}

TITLE_PREFIX_BLACKLIST = [
    r"^Image \d+",
    r"^Sorry",
    r"^Internal Server Error",
    r"^No results",
    r"^Page \d+ of",
]

_TITLE_PREFIX_RE = re.compile("|".join(TITLE_PREFIX_BLACKLIST), re.IGNORECASE)

ERROR_TITLE_KEYWORDS = [
    "no results", "sorry", "internal server error",
    "captcha", "suspended", "blocked", "access denied",
    "error", "403", "404", "500", "502", "503",
    "too many requests", "rate limit", "service unavailable"
]

ROUND_WEIGHTS = {0: 1.0, 1: 0.8, 2: 0.6}
R3_SKIP_EN_NODES = True
EARLY_STOP_THRESHOLD = 10

# Anubis cookie cache: domain -> (cookie_dict, expiry_timestamp)
_anubis_cookie_cache = {}
_anubis_cache_lock = threading.Lock()
ANUBIS_COOKIE_TTL = 1800  # 30 minutes

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


# ============================================================
# Anubis PoW Bypass
# ============================================================

def _solve_anubis_pow(random_data, difficulty):
    """Solve Anubis SHA-256 Proof-of-Work. Returns (nonce, hex_hash)."""
    target_prefix = "0" * difficulty
    nonce = 0
    while True:
        calc = random_data + str(nonce)
        h = hashlib.sha256(calc.encode()).hexdigest()
        if h.startswith(target_prefix):
            return nonce, h
        nonce += 1
        if nonce > 10_000_000:
            raise RuntimeError("PoW solve exceeded 10M iterations")


def anubis_bypass(session, url):
    """
    Bypass Anubis bot protection for a given URL.
    Returns True if bypassed (or not needed), False on failure.

    The bypass protocol:
    1. GET the URL; if no Anubis challenge, return True.
    2. Extract challenge JSON from <script id="anubis_challenge">.
    3. Solve SHA-256 PoW (SHA256(randomData + str(nonce))).
    4. GET pass-challenge endpoint with verification cookie attached.
    5. Server sets auth cookie; session now has access.
    """
    domain = urlparse(url).netloc

    # Check cache first
    with _anubis_cache_lock:
        cached = _anubis_cookie_cache.get(domain)
        if cached and time.time() < cached[1]:
            for k, v in cached[0].items():
                session.cookies.set(k, v, domain=domain)
            return True

    try:
        resp = session.get(url, timeout=10, allow_redirects=False)
    except Exception:
        return False

    if "anubis_challenge" not in resp.text:
        return True  # Not protected

    m = re.search(r'<script id="anubis_challenge" type="application/json">(.*?)</script>', resp.text, re.DOTALL)
    if not m:
        return False

    try:
        challenge_data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return False

    challenge = challenge_data.get("challenge") if isinstance(challenge_data, dict) else None
    if challenge is None:
        return False  # Block, not challenge — cannot bypass

    difficulty = challenge.get("difficulty", 4)
    random_data = challenge.get("randomData", "")
    challenge_id = challenge.get("id", "")

    if not random_data or not challenge_id:
        return False

    try:
        nonce, hash_hex = _solve_anubis_pow(random_data, difficulty)
    except RuntimeError:
        return False

    origin = f"{urlparse(url).scheme}://{domain}"
    pass_url = f"{origin}/.within.website/x/cmd/anubis/api/pass-challenge"
    params = {
        "id": challenge_id,
        "response": hash_hex,
        "nonce": str(nonce),
        "redir": url,
        "elapsedTime": "50",
    }

    try:
        resp2 = session.get(pass_url, params=params, timeout=10, allow_redirects=True)
    except Exception:
        return False

    if resp2.status_code != 200:
        return False

    # Verify we're not still blocked
    if "anubis_challenge" in resp2.text:
        return False

    # Cache the auth cookie
    cookie_dict = {}
    for cookie in session.cookies:
        if "anubis" in cookie.name.lower():
            cookie_dict[cookie.name] = cookie.value

    if cookie_dict:
        with _anubis_cache_lock:
            _anubis_cookie_cache[domain] = (cookie_dict, time.time() + ANUBIS_COOKIE_TTL)

    return True


# ============================================================
# Node pool
# ============================================================

def get_node_pool():
    """Fetch candidate nodes from searx.space, filter by TLS grade and response time."""
    url = "https://searx.space/data/instances.json"
    try:
        data = requests.get(url, timeout=15).json().get("instances", {})
        us_gb = []
        other = []
        for base_url, info in data.items():
            tls_grade = info.get("tls", {}).get("grade", "")
            if tls_grade not in ("A+", "A"):
                continue
            timing = info.get("timing", {}).get("initial", {}).get("all", {}).get("value", 99)
            if timing > 5.0:
                continue
            if info.get("network_type") == "tor":
                continue
            issuer_country = info.get("tls", {}).get("certificate", {}).get("issuer", {}).get("countryName", "")
            if issuer_country in ("US", "GB") or ".us" in base_url or ".uk" in base_url:
                us_gb.append((base_url, timing))
            else:
                other.append((base_url, timing))

        us_gb.sort(key=lambda x: x[1])
        other.sort(key=lambda x: x[1])
        return [n[0] for n in us_gb[:5]], [n[0] for n in other[:8]]
    except Exception:
        return (
            ["https://paulgo.io/", "https://searx.dresden.network/"],
            ["https://search.ononoki.org/", "https://searx.work/"]
        )


# ============================================================
# HTML result parser (for direct SearX fetch)
# ============================================================

def parse_html_results(html_text):
    """Extract search results from SearX HTML page."""
    results = []

    # SearX HTML results are in <article class="result ..."> blocks
    # Each has <h3><a href="...">title</a></h3> and <p class="content">snippet</p>
    article_pattern = re.compile(
        r'<article[^>]*class="[^"]*result[^"]*"[^>]*>(.*?)</article>',
        re.DOTALL | re.IGNORECASE
    )

    for article_match in article_pattern.finditer(html_text):
        article = article_match.group(1)

        # Extract title from <h3><a href="URL">title</a></h3>
        h3_match = re.search(r'<h3[^>]*>\s*<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', article, re.DOTALL)
        if h3_match:
            url = h3_match.group(1).strip()
            title = re.sub(r'<[^>]+>', '', h3_match.group(2)).strip()
        else:
            # Fallback: first link in article
            url_match = re.search(r'<a[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>', article, re.DOTALL)
            if not url_match:
                continue
            url = url_match.group(1).strip()
            title = re.sub(r'<[^>]+>', '', url_match.group(2)).strip()

        if not title or len(title) < 3:
            continue
        if not url or not url.startswith('http'):
            continue

        # Extract snippet from <p class="content"> or <span class="content">
        snippet = ""
        snippet_match = re.search(r'<p[^>]*class="[^"]*content[^"]*"[^>]*>(.*?)</p>', article, re.DOTALL)
        if snippet_match:
            snippet = re.sub(r'<[^>]+>', '', snippet_match.group(1)).strip()

        # Apply noise filters
        url_domain = urlparse(url).netloc.lower()
        if any(pat in url_domain for pat in DOMAIN_BLACKLIST_PATTERNS):
            continue
        if "searx" in url.lower():
            continue
        url_path = urlparse(url).path.lower()
        if any(url_path.endswith(ext) for ext in STATIC_EXTENSIONS):
            continue
        parsed_path = urlparse(url).path
        if any(parsed_path.startswith(p) for p in PATH_BLACKLIST):
            continue
        if title in TITLE_BLACKLIST:
            continue
        if _TITLE_PREFIX_RE.search(title):
            continue
        title_lower = title.lower()
        if any(kw in title_lower for kw in ERROR_TITLE_KEYWORDS):
            continue
        if len(title) < 3 or title.isdigit():
            continue
        if any(pat in url_domain for pat in GOVERNMENT_DOMAIN_PATTERNS):
            continue

        results.append({"title": title, "url": url, "snippet": snippet})

    # Fallback: if article pattern didn't match, try simpler link extraction
    if not results:
        # Look for result links in a more generic way
        link_pattern = re.compile(
            r'<a[^>]*class="[^"]*url_header[^"]*"[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>',
            re.DOTALL | re.IGNORECASE
        )
        for m in link_pattern.finditer(html_text):
            url = m.group(1).strip()
            title = re.sub(r'<[^>]+>', '', m.group(2)).strip()
            if title and len(title) >= 3:
                url_domain = urlparse(url).netloc.lower()
                if "searx" in url.lower():
                    continue
                if any(pat in url_domain for pat in DOMAIN_BLACKLIST_PATTERNS):
                    continue
                results.append({"title": title, "url": url, "snippet": ""})

    return results


def parse_markdown_results(md_text):
    """Extract search result links from Jina-returned Markdown text."""
    results = []
    pattern = r"\[([^\]]+)\]\((https?://[^\)]+)\)"
    matches = re.findall(pattern, md_text)

    for title, url in matches:
        title = title.strip()
        url = url.strip()

        if "jina.ai" in url:
            continue
        url_domain = urlparse(url).netloc.lower()
        if any(pat in url_domain for pat in DOMAIN_BLACKLIST_PATTERNS):
            continue
        if "searx" in url.lower():
            continue
        url_path = urlparse(url).path.lower()
        if any(url_path.endswith(ext) for ext in STATIC_EXTENSIONS):
            continue
        parsed_path = urlparse(url).path
        if any(parsed_path.startswith(p) for p in PATH_BLACKLIST):
            continue
        if title in TITLE_BLACKLIST:
            continue
        if _TITLE_PREFIX_RE.search(title):
            continue
        title_lower = title.lower()
        if any(kw in title_lower for kw in ERROR_TITLE_KEYWORDS):
            continue
        if len(title) < 3 or title.isdigit():
            continue
        if any(pat in url_domain for pat in GOVERNMENT_DOMAIN_PATTERNS):
            continue
        if title.count("›") >= 2 or title.count("|") >= 3:
            continue

        results.append({"title": title, "url": url})

    return results


# ============================================================
# Search functions
# ============================================================

def _extract_keywords(query_text):
    """Extract keywords and bigrams from query text for relevance checking."""
    stop_words = {
        "的", "和", "与", "及", "了", "在", "是", "有", "等", "这", "那",
        "the", "a", "an", "of", "in", "for", "and", "or", "with", "to", "is", "are",
    }
    keywords = set()
    for w in re.split(r"[\s,，、；;]+", query_text):
        w = w.strip().lower()
        if len(w) >= 2 and w not in stop_words:
            keywords.add(w)
    bigrams = set()
    words = query_text.lower().split()
    for i in range(len(words) - 1):
        if words[i] not in stop_words and words[i + 1] not in stop_words:
            bigrams.add(f"{words[i]} {words[i + 1]}")
    return keywords, bigrams


def direct_search(node_url, query, language="all", weight=1.0):
    """
    Fetch search results directly from a SearX node.
    Bypasses Anubis if needed. Returns (results_list, weight).
    """
    search_url = f"{node_url}search?q={quote_plus(query)}&language={language}"
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    try:
        # Bypass Anubis if present
        if not anubis_bypass(session, search_url):
            return [], weight

        r = session.get(search_url, timeout=12)
        if r.status_code != 200:
            return [], weight

        body = r.text
        body_lower = body[:2000].lower()

        # Check for zero-result / error signals
        zero_result_signals = [
            "sorry! no results were found",
            "no results were found",
            "no results found",
            "internal server error",
            "administrator has misconfigured",
        ]
        if any(sig in body_lower for sig in zero_result_signals):
            return [], weight
        if len(body.strip()) < 500:
            return [], weight

        # Try JSON first
        try:
            # Some instances support ?format=json
            json_url = f"{node_url}search?q={quote_plus(query)}&language={language}&format=json"
            r_json = session.get(json_url, timeout=8)
            if r_json.status_code == 200 and '"results"' in r_json.text:
                data = r_json.json()
                json_results = []
                for item in data.get("results", []):
                    url = item.get("url", "")
                    title = item.get("title", "")
                    if url and title:
                        json_results.append({"title": title, "url": url})
                if json_results:
                    return json_results, weight
        except Exception:
            pass

        # Parse HTML
        html_results = parse_html_results(body)
        if html_results:
            return html_results, weight

        return [], weight

    except Exception:
        return [], weight


def proxy_search(node_url, query, language="all", weight=1.0):
    """Fetch search results from a SearX node via Jina proxy (fallback)."""
    search_link = f"{node_url}search?q={query.replace(' ', '+')}&language={language}"
    proxy_url = f"https://r.jina.ai/{search_link}"
    try:
        r = requests.get(proxy_url, timeout=12)
        if r.status_code != 200:
            return [], weight
        body = r.text
        body_lower = body[:2000].lower()
        zero_result_signals = [
            "sorry! no results were found",
            "no results were found",
            "no results found",
            "internal server error",
            "administrator has misconfigured",
        ]
        if any(sig in body_lower for sig in zero_result_signals):
            return [], weight
        if len(body.strip()) < 500:
            return [], weight
        return parse_markdown_results(body), weight
    except Exception:
        return [], weight


def run_pro_search(q_zh, q_en):
    """
    Multi-round distributed search with early termination.

    v5 changes:
    - Direct fetch with Anubis bypass as primary method
    - Jina proxy as fallback
    - HTML parsing for instances without JSON support
    - Cookie caching to avoid re-solving challenges
    """
    us_gb, fast_ap = get_node_pool()
    all_results = {}

    zh_rounds = [q.strip() for q in q_zh.split(";") if q.strip()]
    en_rounds = [q.strip() for q in q_en.split(";") if q.strip()]

    max_rounds = max(len(zh_rounds), len(en_rounds))
    zh_rounds += [""] * (max_rounds - len(zh_rounds))
    en_rounds += [""] * (max_rounds - len(en_rounds))

    all_query_text = " ".join(zh_rounds + en_rounds)
    query_keywords, query_bigrams = _extract_keywords(all_query_text)

    def collect_results(result_futures):
        for f in result_futures:
            try:
                results, weight = f.result()
            except Exception:
                continue
            for idx, res in enumerate(results):
                url = res["url"].rstrip("/")
                score = weight * (1.0 / (idx + 10))
                if url not in all_results:
                    all_results[url] = {
                        "title": res["title"],
                        "hits": 1,
                        "score": score,
                        "original_url": res["url"],
                        "jina_url": f"https://r.jina.ai/{res['url']}"
                    }
                else:
                    all_results[url]["hits"] += 1
                    all_results[url]["score"] += (score + 1.5)

    for round_idx in range(max_rounds):
        q_z = zh_rounds[round_idx]
        q_e = en_rounds[round_idx]
        if not q_z and not q_e:
            continue
        base_weight = ROUND_WEIGHTS.get(round_idx, 0.6)
        if round_idx >= 2 and R3_SKIP_EN_NODES:
            en_nodes = []
        else:
            en_nodes = us_gb

        with ThreadPoolExecutor(max_workers=12) as executor:
            futures = []
            for n in en_nodes:
                if q_e:
                    futures.append(executor.submit(direct_search, n, q_e, "en-US", base_weight * 1.5))
                if q_z:
                    futures.append(executor.submit(direct_search, n, q_z, "all", base_weight))
            for n in fast_ap:
                if q_z:
                    futures.append(executor.submit(direct_search, n, q_z, "all", base_weight))
            collect_results(futures)

        if len(all_results) >= EARLY_STOP_THRESHOLD and round_idx < max_rounds - 1:
            break

    # If direct search yielded too few results, try Jina proxy fallback
    if len(all_results) < 5:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = []
            for n in (us_gb + fast_ap)[:6]:
                if q_zh:
                    futures.append(executor.submit(proxy_search, n, q_zh.split(";")[0], "all", 0.5))
            collect_results(futures)

    filtered_results = []
    for item in all_results.values():
        title_lower = item["title"].lower()
        url_lower = item["original_url"].lower()
        domain = urlparse(item["original_url"]).netloc.lower()
        bigram_hit = any(bg in title_lower for bg in query_bigrams)
        keyword_hit = any(kw in title_lower or kw in domain or kw in url_lower for kw in query_keywords)
        if bigram_hit or keyword_hit:
            filtered_results.append(item)

    sorted_res = sorted(filtered_results, key=lambda x: x["score"], reverse=True)
    return sorted_res[:15]


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(json.dumps({
            "error": "Usage: python3 searx_pro_engine.py <ZH_QUERY> <EN_QUERY>"
                   "\nSeparate multiple rounds with semicolons: R1;R2;R3"
        }))
        sys.exit(1)
    q_zh, q_en = sys.argv[1], sys.argv[2]
    t0 = time.time()
    final_15 = run_pro_search(q_zh, q_en)
    elapsed = round(time.time() - t0, 1)

    zh_rounds = len([q for q in q_zh.split(";") if q.strip()])
    en_rounds = len([q for q in q_en.split(";") if q.strip()])

    print(json.dumps({
        "meta": {
            "version": 5,
            "rounds_configured": max(zh_rounds, en_rounds),
            "effective_results": len(final_15),
            "elapsed_sec": elapsed,
        },
        "results": final_15
    }, indent=2, ensure_ascii=False))
