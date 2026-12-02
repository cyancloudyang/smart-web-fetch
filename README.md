# Smart-Web-Fetch

**Multi-node bilingual SearXNG search for AI agents — with node health diagnostics.**

[English](#english) | [中文](#中文)

---

<a name="english"></a>
## English

Smart-Web-Fetch is a search skill for AI agents (Claude Code, Gemini CLI, Hermes,
or any LLM with shell access). It queries several distributed SearXNG instances in
parallel, ranks results by cross-node consensus, and — unlike a naive scraper —
reports **why** a node failed.

### Why v6

A census of all 91 instances published by `searx.space` (2026-12-02) found the
public fleet in five states at once: 54 answered 200 with a JS/CAPTCHA wall or an
empty page, 10 answered 403 with an Anubis PoW challenge, ~10 answered 5xx, and
roughly one answered with parseable results on an un-paced request.

v5 collapsed all of that into `effective_results: 0`. v6 classifies every
response, keeps a per-node health cache with TTLs, and escalates between two
acquisition channels. Full evidence:
[`references/node-failure-taxonomy.md`](skills/smart-web-fetch/references/node-failure-taxonomy.md).

### Features

- **Bilingual alignment**: ZH (`language=zh-CN`) and EN (`language=en-US`) in one
  run, results interleaved so one language cannot crowd out the other.
- **Node health cache**: what each instance did last time, with per-class TTLs.
- **Failure taxonomy**: `OK` / `EMPTY` / `GATED` / `CHALLENGE_*` / `RATE_LIMITED` /
  `HTTP_ERROR` / `TIMEOUT` / …
- **Two channels**: direct (JSON → HTML, Anubis PoW solved in-process) and
  [Jina reader](https://r.jina.ai) escalation when direct is gated or throttled.
- **Consensus ranking**: `hits` = number of independent nodes that returned a URL.
- **Auditable runs**: `run.json` per run (per-node events) and a manifest for
  every saved deliverable.
- **Offline test suite**: 25 cases against a local mock SearXNG, run in CI.

### Structure

```text
.
├── skills/
│   └── smart-web-fetch/
│       ├── SKILL.md                    # agent-facing operational guide
│       ├── scripts/
│       │   └── searx_pro_engine.py     # the engine (single source of truth)
│       └── references/
│           ├── anubis-bypass.md
│           └── node-failure-taxonomy.md
├── scripts/
│   └── searx_pro_engine.py             # deprecated shim → skill copy (removed in v7)
├── tests/
│   └── test_engine.py                  # offline unit + integration tests
├── .github/workflows/ci.yml
├── requirements.txt
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
└── README.md
```

### Installation

1. **Clone**:
```bash
git clone https://github.com/cyancloudyang/smart-web-fetch.git
cd smart-web-fetch
```

2. **Dependencies** (Python 3.11+):
```bash
pip install -r requirements.txt
```

3. **Install the skill** — copy the whole directory, not just `SKILL.md`:
```bash
cp -R skills/smart-web-fetch ~/.agents/skills/    # or ~/.claude/skills/, ~/.gemini/skills/
```

### Usage

```bash
python3 skills/smart-web-fetch/scripts/searx_pro_engine.py \
  "核心关键词;扩展关键词" "core keywords;expanded keywords"
```

Useful flags:

```bash
# save a deliverable + manifest (intermediates stay in $TMPDIR)
... --out ~/artifacts/2026-12-02-topic/results.json

# live census of the fleet; refreshes the health cache
... --doctor

# use a single (self-hosted) instance — recommended, see below
... --searxng http://localhost:8888 --channels direct

# offline self-check
... --self-test
```

Exit codes: `0` results, `2` ran but produced nothing (degraded), `1` usage error.

### Self-hosted instance (recommended)

The public fleet is gated and rate-limits shared egress IPs. One container
removes both problems:

```bash
docker run -d --name searxng -p 8888:8080 searxng/searxng
export SEARXNG_URL=http://localhost:8888
```

### Tests

```bash
python -m unittest discover -s tests -v
```

---

<a name="中文"></a>
## 中文

Smart-Web-Fetch 是给 AI Agent（Claude Code、Gemini CLI、Hermes，或任何能执行 shell 的
LLM）用的搜索技能。它并行查询多个 SearXNG 实例、按跨节点共识排序，并且——不像粗暴的
爬虫——会告诉你**每个节点为什么失败**。

### v6 为什么重写

对 `searx.space` 公布的 91 个实例做全量普查（2026-12-02）：54 个返回 200 但内容是
JS/CAPTCHA 门禁页或空页，10 个返回 403 + Anubis PoW，约 10 个 5xx；不节流情况下能
正常出结果的只有 1 个左右。

v5 把这一切都塌成一句 `effective_results: 0`。v6 对每个响应分类、维护带 TTL 的节点健康
缓存，并在两条取数通道之间自动升级。完整证据见
[`references/node-failure-taxonomy.md`](skills/smart-web-fetch/references/node-failure-taxonomy.md)。

### 核心特性

- **双语对齐**：中文走 `language=zh-CN`、英文走 `en-US`，结果按语言交错——
  实测 `language=all` 会让中文查询返回 YouTube 样板页。
- **节点健康缓存**：记录每个实例上次的表现，分类别 TTL。
- **失败分类学**：`OK` / `EMPTY` / `GATED` / `CHALLENGE_*` / `RATE_LIMITED` /
  `HTTP_ERROR` / `TIMEOUT` …
- **双通道**：direct（先 JSON 后 HTML，进程内解 Anubis PoW）+ Jina 阅读器兜底升级。
- **共识排序**：`hits` = 返回该链接的独立节点数。
- **可审计**：每次运行有 `run.json`（逐节点事件），交付文件带 manifest。
- **离线测试**：25 例，跑在本地 mock SearXNG 上，CI 覆盖。

### 安装

```bash
git clone https://github.com/cyancloudyang/smart-web-fetch.git
cd smart-web-fetch
pip install -r requirements.txt                 # 需要 Python 3.11+
cp -R skills/smart-web-fetch ~/.agents/skills/  # 必须整目录复制，不能只拷 SKILL.md
```

### 使用

```bash
python3 skills/smart-web-fetch/scripts/searx_pro_engine.py \
  "核心关键词;扩展关键词" "core keywords;expanded keywords"

# 保存交付文件（中间物留在 $TMPDIR）
... --out ~/artifacts/2026-12-02-topic/results.json

# 节点普查 + 刷新健康缓存
... --doctor

# 用单个自建实例（推荐）
... --searxng http://localhost:8888 --channels direct
```

退出码：`0` 有结果，`2` 跑完但没结果（降级），`1` 用法错误/异常。

### 自建实例（推荐）

公共池既有门禁又对共享出口 IP 限流，一个容器同时解决两件事：

```bash
docker run -d --name searxng -p 8888:8080 searxng/searxng
export SEARXNG_URL=http://localhost:8888
```

---

## License / 许可证

MIT
