"""Offline test suite for searx_pro_engine v6.

No internet access is required: network paths are exercised against a local
ThreadingHTTPServer that imitates the SearXNG JSON/HTML endpoints.

Run:  python -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "skills" / "smart-web-fetch" / "scripts"
sys.path.insert(0, str(ENGINE_DIR))

import searx_pro_engine as engine  # noqa: E402


HTML_PAGE = """
<html><body>
<article class="result result-default">
  <a class="url_header" href="https://example.com/a">example.com › a</a>
  <h3><a href="https://example.com/a">Asyncio TaskGroup explained</a></h3>
  <p class="content">Structured concurrency in Python 3.11.</p>
</article>
<article class="result result-default">
  <h3><a href="https://docs.python.org/3/library/asyncio.html">asyncio — Asynchronous I/O</a></h3>
  <p class="content">The event loop and tasks.</p>
</article>
</body></html>
"""

JINA_PAGE = """Title: Example
URL Source: https://node.example/search?q=x
Final URL: https://node.example/search?q=x

Markdown Content:
[https://example.com › a](https://example.com/a)
### [Asyncio TaskGroup explained](https://example.com/a)

snippet here

[cached](https://web.archive.org/web/https://example.com/a)
"""


class MockSearxHandler(BaseHTTPRequestHandler):
    """Minimal SearXNG stand-in. Behaviour is selected by the test server's mode."""

    mode = "json"

    def log_message(self, format, *args):  # noqa: A002 - matches the base signature
        pass

    def do_GET(self):  # noqa: N802
        parsed = urlsplit(self.path)
        qs = parse_qs(parsed.query)
        if parsed.path.rstrip("/") not in ("/search", ""):
            self.send_error(404)
            return
        if not qs.get("q"):
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return

        if self.mode == "rate_limited":
            self.send_response(429)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Too Many Requests")
            return

        if self.mode == "anubis":
            body = ('<html><body><script id="anubis_challenge" type="application/json">'
                    '{"challenge": null}</script>Anubis</body></html>').encode()
            self.send_response(403)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)
            return

        if qs.get("format") == ["json"]:
            payload = {"results": [
                {"url": "https://example.com/a", "title": "Asyncio TaskGroup explained",
                 "content": "Structured concurrency"},
                {"url": "https://docs.python.org/3/library/asyncio.html",
                 "title": "asyncio — Asynchronous I/O", "content": "The event loop"},
            ]}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return

        body = HTML_PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)


class MockServer:
    def __init__(self, mode="json"):
        handler = type("Handler", (MockSearxHandler,), {"mode": mode})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/"

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class EngineUnitTests(unittest.TestCase):
    def test_canonical_url_strips_tracking(self):
        self.assertEqual(
            engine.canonical_url("https://www.Example.com/a/?utm_source=x&id=2#frag"),
            "https://example.com/a?id=2",
        )

    def test_canonical_url_sorts_query(self):
        self.assertEqual(engine.canonical_url("https://e.com/p?b=2&a=1"),
                         "https://e.com/p?a=1&b=2")

    def test_terms_are_cjk_aware(self):
        terms = engine.extract_terms("研究生选导师注意事项 asyncio")
        self.assertIn("研究", terms)
        self.assertIn("导师", terms)
        self.assertIn("asyncio", terms)

    def test_relevance_prefers_content_match(self):
        terms = engine.extract_terms("研究生选导师注意事项")
        self.assertGreaterEqual(
            engine.relevance_score("研究生选导师注意事项", "https://x.cn/a", terms), 2)
        self.assertLess(engine.relevance_score("天气预报", "https://x.cn/b", terms), 2)

    def test_classify_rate_limit(self):
        self.assertEqual(engine.classify(429, "Too Many Requests"), engine.RATE_LIMITED)

    def test_classify_anubis(self):
        self.assertEqual(engine.classify(403, '<script id="anubis_challenge">'),
                         engine.CHALLENGE_ANUBIS)

    def test_classify_anubis_error_variant(self):
        self.assertEqual(engine.classify(200, "Anubis could not load its JavaScript"),
                         engine.CHALLENGE_ANUBIS)

    def test_classify_cloudflare(self):
        self.assertEqual(engine.classify(200, "Just a moment..."), engine.CHALLENGE_CLOUDFLARE)

    def test_classify_empty(self):
        self.assertEqual(engine.classify(200, "Sorry! no results were found", 0), engine.EMPTY)

    def test_classify_results_win(self):
        # A challenge marker in a footer must not override real results.
        self.assertEqual(engine.classify(200, "just a moment" * 3, 5), engine.OK)

    def test_html_parser(self):
        results = engine.parse_html_results(HTML_PAGE)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["title"], "Asyncio TaskGroup explained")
        self.assertIn("Structured concurrency", results[0]["snippet"])

    def test_json_parser(self):
        payload = {"results": [{"url": "https://e.com/a", "title": "A page", "content": "x"}]}
        self.assertEqual(len(engine.parse_json_results(payload)), 1)

    def test_markdown_parser_prefers_headings(self):
        results = engine.parse_markdown_results(JINA_PAGE)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Asyncio TaskGroup explained")
        self.assertTrue(all("web.archive.org" not in r["url"] for r in results))

    def test_markdown_parser_ignores_images(self):
        md = "![Image 11](https://node.example/favicon_proxy?h=1)\n### [Good](https://e.com/x)\n"
        results = engine.parse_markdown_results(md)
        self.assertEqual([r["url"] for r in results], ["https://e.com/x"])

    def test_noise_filters_instance_homepages(self):
        engine._INSTANCE_HOSTS.add("node.example")
        try:
            self.assertTrue(engine._is_noise("https://node.example/", "SearXNG - node"))
        finally:
            engine._INSTANCE_HOSTS.discard("node.example")

    def test_gov_domains_opt_in(self):
        self.assertTrue(engine._is_noise("https://www.gov.cn/a", "国务院通知"))
        self.assertFalse(engine._is_noise("https://www.gov.cn/a", "国务院通知", allow_gov=True))

    def test_pow_solution_is_valid(self):
        nonce, digest = engine.solve_pow("abc", 1)
        import hashlib
        self.assertTrue(digest.startswith("0"))
        self.assertEqual(digest, hashlib.sha256(f"abc{nonce}".encode()).hexdigest())

    def test_final_url_parsing(self):
        self.assertEqual(engine._final_url_from_jina(JINA_PAGE),
                         "https://node.example/search?q=x")
        self.assertIsNone(engine._final_url_from_jina("no header"))

    def test_interleave_keeps_both_languages(self):
        items = [{"lang": "en", "n": i} for i in range(10)] + [{"lang": "zh", "n": i} for i in range(3)]
        merged = engine._interleave_by_lang(items, 6)
        self.assertEqual(sum(1 for i in merged if i["lang"] == "zh"), 3)
        self.assertEqual(len(merged), 6)


class EngineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["SWF_HEALTH_FILE"] = str(Path(self.tmp.name) / "nodes.json")

    def _cfg(self, url, **kwargs):
        return engine.Config(en="python asyncio", searxng_url=url, timeout=5,
                             max_nodes=2, target_results=5, **kwargs)

    def test_json_endpoint_end_to_end(self):
        with MockServer("json") as url:
            payload = engine.run_search(self._cfg(url))
        self.assertEqual(payload["meta"]["version"], engine.VERSION)
        self.assertEqual(payload["meta"]["effective_results"], 2)
        self.assertFalse(payload["meta"]["degraded"])
        urls = {r["url"] for r in payload["results"]}
        self.assertIn("https://example.com/a", urls)

    def test_rate_limited_run_is_degraded(self):
        with MockServer("rate_limited") as url:
            payload = engine.run_search(self._cfg(url, channels=("direct",)))
        self.assertEqual(payload["results"], [])
        self.assertTrue(payload["meta"]["degraded"])
        self.assertEqual(payload["meta"]["failure_summary"].get(engine.RATE_LIMITED), 1)

    def test_anubis_block_mode_is_reported(self):
        with MockServer("anubis") as url:
            payload = engine.run_search(self._cfg(url, channels=("direct",)))
        self.assertEqual(payload["meta"]["failure_summary"].get(engine.CHALLENGE_ANUBIS), 1)

    def test_out_file_and_manifest(self):
        out = Path(self.tmp.name) / "results.json"
        with MockServer("json") as url:
            cfg = self._cfg(url)
            cfg.out = out
            cfg.workdir = Path(self.tmp.name) / "work"
            engine.run_search(cfg)
        self.assertTrue(out.exists())
        manifest = json.loads((out.parent / (out.name + ".manifest.json")).read_text())
        self.assertEqual(manifest["schema"], "smart-web-fetch/manifest/v1")
        self.assertEqual(len(manifest["sha256"]), 64)

    def test_cli_self_test(self):
        self.assertEqual(engine.main(["--self-test"]), 0)

    def test_cli_no_args_is_usage_error(self):
        self.assertEqual(engine.main([]), 1)


if __name__ == "__main__":
    unittest.main()
