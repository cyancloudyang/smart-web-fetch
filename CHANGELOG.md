# Changelog

所有重要的更改都会记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
并且本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [6.0.0] - 2026-12-02

v6 是对「取数层」的重写，依据是对 `searx.space` 公布的 91 个实例做的全量普查。
证据与失败分类见 `references/node-failure-taxonomy.md`。

### 修复

- **选节点用错了信号**：v5 只看 TLS 等级与首包延迟，忽略 `timing.search.success_percentage`
  和 `working_engines`（即"这站搜不出结果"的官方标注）。英文节点池（按 "US/GB 签发者" 筛）
  塌缩到约 5 个，其中多个是死的。v6 按搜索质量字段排序，不再有近乎空的英文池。
- **Anubis 绕过成功却报失败**：`pass-challenge` 返回 `302` 并下发 auth cookie；v5 跟随跳转，
  从搜索端点拿到 `429` 后判 `False`，把好 cookie 扔掉。现在用 `allow_redirects=False` +
  以 cookie 是否存在判定成功。
- **中文查询永远匹配不上**：后置过滤按空格分词，中文整句变成一个长 token。v6 改为
  CJK 二元/三元组 + 加权评分。
- **`language=all` 静默毁掉中文结果**：实测同一节点同一查询，`all` 返回 YouTube 样板页，
  `zh-CN` 返回知乎/B站/高校通知。中文通道默认 `zh-CN`，英文默认 `en-US`。
- **所有失败都长得像"没结果"**：429、Anubis 墙、JS 门禁、真空页全部塌成 `[]`；
  现在各自是独立状态。
- **双语输出会退化成单语**：英文结果分数高，占满前 15 条；现在按语言交错排序。
- **Jina Markdown 解析把面包屑和 archive 链接当结果**，并把 `![Image 11](...)` 当标题。
- **实例首页混入结果**：`/search` 被 302 到 `/` 时，节点首页（兄弟实例列表）被当作结果。
- **过宽的 "searx" 子串过滤**会误杀 `github.com/searxng/searxng` 这类正常结果；现在只匹配 host。

### 新增

- 响应分类学：`OK`、`EMPTY`、`GATED`、
  `CHALLENGE_{ANUBIS,CLOUDFLARE,JS,CAPTCHA,OTHER}`、`RATE_LIMITED`、`HTTP_ERROR`、
  `TIMEOUT`、`CONN_ERROR`、`TLS_ERROR`、`TINY`。
- `--doctor`：全量节点普查，写健康缓存。
- 节点健康缓存（分类别 TTL）：`~/.cache/smart-web-fetch/nodes.json`，可用 `SWF_HEALTH_FILE` 覆盖。
- 双通道 + 自动升级：`direct`（JSON → HTML → Anubis PoW）与 `jina`（`r.jina.ai`）；
  某语言产出过少时，对该语言追加第二波。
- `--searxng URL` / `SEARXNG_URL`：单一（自建）实例模式。
- 三面输出纪律：代码在仓库、中间物在 `--workdir`（`run.json` 含每节点事件）、
  产出物走 stdout 或 `--out` 并附 `.manifest.json`（钉住查询哈希、引擎哈希、环境）。
- `--self-test`（离线）与 25 例 unittest（本地 mock SearXNG，零联网），
  GitHub Actions CI 覆盖 Python 3.11/3.12。
- `requirements.txt`、`references/node-failure-taxonomy.md`。

### 变更

- **引擎移入技能目录**：`skills/smart-web-fetch/scripts/searx_pro_engine.py`。
  v5 只在仓库根 `scripts/` 放脚本，导致文档里"复制技能目录"装出来的技能跑不起来。
  旧路径保留 10 行弃用 shim（v7 移除）。
- 默认值按"处处门禁"的现实重调：`--max-nodes 8`、`--concurrency 5`、`--direct-budget 6s`、
  Jina 并发 3（其限额为 20 请求/分钟）。
- `SKILL.md` 重写：修正安装说明，补充退出码、失败分类学、通道阶梯与三面纪律。

### 移除

- "公共实例全挂"与"SearXNG 做不了中文查询"两条笼统结论——它们都是上述缺陷的症状。

## [5.0.0] - 2026-11-01

### Anubis PoW 自动化绕过

- ✨ 集成 Anubis (TecharoHQ/anubis) Proof-of-Work 挑战求解器
- ✨ 直接 SearX fetch + Anubis 绕过（不再仅依赖 Jina proxy）
- ✨ HTML 结果解析器（针对 JSON 格式被禁用的实例）
- ✨ 按域名 Cookie 缓存（TTL 30min，避免重复求解）
- ✨ 回退链：Direct+Anubis → Jina proxy → 跳过节点
- 📖 新增 references/anubis-bypass.md 完整绕过文档
- 🔧 SKILL.md 更新：Anubis bypass 为推荐首选方案 (option 0)

## [1.0.0] - 2026-04-28

### 初始发布

- ✨ 多节点分布式 SearX 搜索引擎
- ✨ 双语（中文/英文）搜索对齐
- ✨ 多级查询策略（R1/R2/R3）
- ✨ 智能噪声过滤和结果排名
- ✨ Jina Proxy 集成，支持全文提取
- ✨ 早期终止机制优化性能
- ✨ AI Agent Skill 格式支持
