# Changelog

所有重要的更改都会记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
并且本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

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
