# Anubis Proof-of-Work Bypass for SearXNG Instances

Automated, script-based bypass for Anubis (TecharoHQ/anubis) bot protection on public SearXNG instances. No browser, no paid API, no self-hosting required. Preferred over Plan A/C per user preference.

## Mechanism

Anubis serves a SHA-256 PoW challenge page instead of search results. The challenge is embedded as JSON in `<script id="anubis_challenge" type="application/json">`. Solving it and submitting the answer grants an auth cookie that unlocks the instance.

### Challenge Page Structure

```json
{
  "rules": {"algorithm": "fast", "difficulty": 2},
  "challenge": {
    "id": "<uuid>",
    "randomData": "<hex string, ~128 chars>",
    "difficulty": 2,
    "spent": false
  }
}
```

### PoW Solution

Find the smallest non-negative integer `nonce` such that:

```
SHA256(randomData_as_utf8_string + str(nonce))  →  hex digest with `difficulty` leading '0' hex digits
```

Note: `randomData` is used as a **UTF-8 hex string** (not decoded to bytes). At difficulty 2, the winning nonce typically lands under 1000 — search takes <1ms.

### Null Challenge (Block, Not Challenge)

Some Anubis deployments are configured to **block** rather than challenge — the script tag contains `null` instead of a challenge object:

```html
<script id="anubis_challenge" type="application/json">null</script>
```

These instances cannot be bypassed with PoW. The bypass function must check `if challenge is None: return False` before attempting to solve. Treat null-challenge instances as permanently blocked and skip them in node pools.

### SearXNG HTML Result Structure (for parsing)

When JSON format (`?format=json`) is disabled, parse the HTML results page. SearXNG simple theme renders results as:

```html
<article class="result result-default ...">
  <div class="result_inner">
    <a class="url_header" href="URL">...</a>       <!-- pretty URL breadcrumb -->
    <div class="url_wrapper">...</div>
    <h3><a href="RESULT_URL">RESULT_TITLE</a></h3>  <!-- actual title + link -->
  </div>
  <p class="content">snippet text</p>
  <div class="engines">...</div>
</article>
```

Key parsing rules:
- Title comes from `<h3><a href="...">title</a></h3>`, NOT the first `<a>` in the article (which is the URL breadcrumb)
- Snippet from `<p class="content">`
- Filter articles where `class` contains "result"

### Pass-Challenge Submission

```
GET {origin}/.within.website/x/cmd/anubis/api/pass-challenge
  ?id=<challenge.id>
  &response=<hex_hash>
  &nonce=<nonce>
  &redir=<original request URL, url-encoded>
  &elapsedTime=<ms spent solving>
```

**Critical**: Must attach the `Set-Cookie` from the initial challenge page response (cookie name is deployment-specific, e.g. `techaro.lol-anubis-cookie-verification=<uuid>`). Without it, the server returns 500 "Oh noes!".

On success (200), the server sets the auth cookie (`techaro.lol-anubis=<jwt>`) which grants access to all subsequent requests on that origin.

**Do not follow the redirect.** `pass-challenge` answers `302` with `Location: <the original search URL>`. If you let the HTTP client follow it, the follow-up request lands on the *search* endpoint, which may answer `429` because the instance's own limiter is engaged. v5 treated that `429` as "bypass failed" and threw away a perfectly good auth cookie. Request with `allow_redirects=False` and judge success by **cookie presence**, not by the status of the followed request:

```python
solved = session.get(pass_url, params=params, timeout=10, allow_redirects=False)
auth = {c.name: c.value for c in session.cookies if "anubis" in c.name.lower()}
if solved.status_code in (200, 204, 301, 302, 303, 307, 308) and auth:
    return True          # solved; the search request is a separate concern
```

### Block Mode and the "could not load" Variant

Two non-solvable Anubis shapes exist and must be distinguished from a missing challenge:

```html
<!-- block mode: no PoW to solve -->
<script id="anubis_challenge" type="application/json">null</script>

<!-- JS-bundle failure: no challenge tag at all, but still Anubis -->
<h1>Making sure you&#39;re not a bot!</h1>
<p>Anubis could not load its JavaScript. The server may be overloaded.</p>
```

The second shape is why "no `anubis_challenge` tag" cannot be read as "no Anubis". Match the UI strings as well (`making sure you're not a bot`, `anubis could not load its JavaScript`), otherwise the page is misclassified as an empty result set.

## Python Implementation

```python
import requests, hashlib, re, json, time

def anubis_bypass(session, url):
    """Solve Anubis PoW challenge for url. Returns True if bypassed."""
    resp = session.get(url, timeout=10, allow_redirects=False)
    if 'anubis_challenge' not in resp.text:
        return True  # Not blocked
    
    m = re.search(r'<script id="anubis_challenge" type="application/json">(.*?)</script>', resp.text, re.DOTALL)
    if not m:
        return False
    challenge_data = json.loads(m.group(1))
    challenge = challenge_data['challenge'] if challenge_data else None
    if challenge is None:
        return False  # Block, not challenge — cannot bypass
    difficulty = challenge['difficulty']
    random_data = challenge['randomData']
    challenge_id = challenge['id']
    
    # Solve PoW
    target_prefix = '0' * difficulty
    nonce = 0
    start = time.time()
    while True:
        calc = random_data + str(nonce)
        h = hashlib.sha256(calc.encode()).hexdigest()
        if h.startswith(target_prefix):
            break
        nonce += 1
    elapsed = int((time.time() - start) * 1000)
    
    # Submit solution with captured cookies
    origin = url.split('/')[0] + '//' + url.split('/')[2]
    pass_url = f"{origin}/.within.website/x/cmd/anubis/api/pass-challenge"
    params = {
        'id': challenge_id,
        'response': h,
        'nonce': str(nonce),
        'redir': url,
        'elapsedTime': str(max(elapsed, 1)),
    }
    resp2 = session.get(pass_url, params=params, timeout=10, allow_redirects=True)
    return resp2.status_code == 200
```

### Usage Pattern

```python
session = requests.Session()
session.headers.update({'User-Agent': 'Mozilla/5.0 ...'})

# Bypass before first request to an Anubis-protected origin
if anubis_bypass(session, 'https://search.mizuki.st/search?q=test&format=html'):
    # Now session has auth cookie; fetch JSON or HTML results
    resp = session.get('https://search.mizuki.st/search?q=test&format=json')
```

### Cookie Persistence

- The auth cookie (`techaro.lol-anubis`) is session-scoped. Reuse the same `requests.Session` for all requests to the same origin.
- Challenge cookies expire (~30 min). If a request returns an Anubis challenge page again, re-run `anubis_bypass()`.
- Different Anubis deployments may use different cookie names. The cookie name prefix is typically `{domain}-anubis` and `{domain}-anubis-cookie-verification`.

### Known Anubis-Protected Instances (as of 2026-10)

Instances behind Anubis (bypassable with this method):
- search.mizuki.st
- search.serpensin.com
- search.lumy.live (also supports JSON format)
- search.undertale.uk
- search.chocolatemoo53.com

### Integration with searx_pro_engine.py

Since v6 the engine implements this directly (`anubis_bypass()` in
`skills/smart-web-fetch/scripts/searx_pro_engine.py`):

1. Direct node requests with a per-origin session and a cookie jar (TTL 30 min).
2. Before querying a node, solve the challenge for the search URL.
3. Try `format=json` first, fall back to the HTML parser.
4. Classify every response (`OK` / `GATED` / `CHALLENGE_*` / `RATE_LIMITED` ...)
   so a failure is a named state instead of an empty list.

The Jina reader channel (`https://r.jina.ai/<node>/search?q=...`) renders the
same pages in a browser, so it passes Anubis, Substation and CAP gates that the
direct channel cannot — at the cost of latency and a 20 requests/minute limit.

### Pitfalls

- **Cookie must be captured**: The initial challenge page response sets a verification cookie. If you create a new session for the pass-challenge request, the cookie is lost and the server returns 500.
- **randomData is a string, not bytes**: `SHA256(randomData_hex_string + str(nonce))`, not `SHA256(bytes.fromhex(randomData) + ...)`. Both may produce valid hashes but only the string version matches the server's validator.
- **redir must be the original URL**: The `redir` parameter must match the URL that triggered the challenge. Using `/` may cause redirect to homepage instead of search results.
- **elapsedTime should be realistic**: Very large or zero values may trigger suspicion. Use actual solve time (typically <100ms at low difficulty).
- **Difficulty varies by instance and policy**: Most public instances use difficulty 2-4. Higher difficulty means longer solve time but still <1s for difficulty ≤6.
- **Rate limiting on pass-challenge**: Some instances return 429 on the pass-challenge endpoint itself (not just search). This is IP-level rate limiting, not a bypass failure. The auth cookie may still be set even on 429 — check `session.cookies` for the auth cookie before declaring failure. If the auth cookie is present, treat as success.
- **HTML parsing: h3 vs url_header**: In SearXNG simple theme, the first `<a>` inside `<article>` is the `url_header` (pretty URL breadcrumb), not the title. The title is in `<h3><a>`. Always extract title from `<h3>` first.
- **Instance blocking mode**: Some Anubis instances return HTTP 403 with `"anubis_challenge": null` (block mode, not challenge mode). No PoW to solve; instance is hard-blocked. Skip these. Check if `challenge` object has non-null `randomData` and `id`.