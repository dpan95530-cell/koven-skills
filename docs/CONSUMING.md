# 应用侧如何消费这套技能索引

三种接法，按「简单 → 强一致」排序。**推荐 A 起步，需要锁定版本时切 B。**

## A. 静态索引 + raw 拉取（默认）

```bash
# 1) 拉轻量索引（约几百 KB，含 name/description/tags 足够做检索）
curl -sL https://raw.githubusercontent.com/dpan95530-cell/koven-skills/main/index.slim.json

# 2) 固定版本：用 tag（推荐），tag 指向的 commit 永远可复现
REF=v2026.12.11
curl -sL "https://raw.githubusercontent.com/dpan95530-cell/koven-skills/$REF/index.json" -o index.json

# 3) 命中后按 path 拉完整技能包（用同一个 REF，内容不可变）
curl -sL "https://raw.githubusercontent.com/dpan95530-cell/koven-skills/$REF/$PATH/SKILL.md"
```

要点：

- 仓库是 **public**，`raw.githubusercontent.com` 无需 token 直接可拉。
- 索引里的 `commit` 是**构建时**的 HEAD，首次构建可能为空（索引文件和它自身所在 commit 不可能自洽）；**锁版本请用 tag**，不要依赖这个字段。
- 索引里的 `files` 列出技能包内全部相对路径，逐个按同一 REF 拉即可。
- 若将来改回 private：`raw` 会 404，改用 GitHub API contents（`gh api repos/<owner>/<repo>/contents/<path>?ref=<tag>`）或内置只读 token。

## B. 稀疏克隆（可靠、可离线）

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/dpan95530-cell/koven-skills.git
cd koven-skills && git sparse-checkout set index.json index.slim.json skills
```

优点：一次拿到索引 + 全部手写技能，`git pull` 增量更新；`bundle_sha256` 用来判断哪些技能真的变了。

## C. 安装到本地技能目录（Hermes / Claude 风格）

本仓库目录结构就是「每个技能一个目录 + SKILL.md」，因此可直接作为 tap / skills 源：

```
<app_home>/skills/<category>/<skill>/SKILL.md
```

`vendors/` 里的技能同样可以直接软链或复制进 `<app_home>/skills/`，前提是你的加载器递归扫描 SKILL.md（Hermes 支持 `skills/<category>/<name>/` 两层）。

## 索引字段契约（schema_version = 2）

顶层：`schema_version / generated_at / commit / counts{skills,plugins,connectors} / skill_count`（兼容旧字段），下面三个数组 `skills[] / plugins[] / connectors[]`。

`skills[]`：

| 字段 | 说明 |
|---|---|
| `kind` | 固定 `skill` |
| `identifier` | `<category>/<name>`，全局唯一，做去重/安装目录名 |
| `source` | `koven`（自有）或 `vendor:<owner>/<repo>` |
| `trust_level` | `trusted`（自有）/ `community`（同步来的） |
| `path` | 仓库内相对路径，如 `skills/meta/skill-authoring` |
| `tags` | 检索词，做关键词召回 |
| `files` | 技能包内全部相对路径（按同一 REF 逐个拉） |
| `bundle_sha256` | 技能包内容哈希，变化即代表需要更新 |
| `upstream` | 仅 vendors：`repo/path/commit/license` |

`plugins[]`：`name / description / path / version / skills[]（技能 identifier 引用）/ connectors[]（连接器 slug）/ mcp_servers[] / bundle_sha256`。

`connectors[]`：`slug / name / description / category / transport（stdio|streamable-http|sse）/ url 或 command / auth / docs / verified_at / mcp_server`（完整 server 定义，可直接合并进 `mcpServers`）。

## 三类资产的用法

- **技能**：命中后把目录整个拉下来放到客户端的 skills 目录（或只注入 `SKILL.md` 正文）。
- **插件**：`plugin.json` 里 `extensions["com.koven.manifest"].skills/connectors` 声明打包内容；直接装插件就等于装一批技能 + MCP。
- **连接器**：取 `mcp_server` 塞进客户端 MCP 配置（键名差异见 [FORMATS.md](FORMATS.md)），再走各家的 OAuth 授权。
- **目录插件**（`catalog_plugins[]`）：外部插件，`path` 为空，安装信息在 `install{repo,sha,subdir}`，按 sha checkout 即可，代码不在本仓库。

## 检索建议

1. 先用 `index.slim.json` 做关键词/BM25 召回（`name` 权重最高，其次 `tags`，再 `description`）。
2. 只把命中的技能正文注入上下文，不要全量注入。
3. `trusted` 优先；`community` 首次使用前应过一遍内容（`vendors/` 里存在 prompt-injection 风险，与 Hermes 的 `skills_guard` 同源问题）。
