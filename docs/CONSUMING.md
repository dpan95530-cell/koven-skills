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
- `index.json.commit` 是**完整 40 位 sha**，指向"只含内容、不含索引"的那次提交。该 sha 下 `files` 里每个路径都必然存在（维护脚本是两段式提交：先提交内容，再用该 sha 生成索引）。
- 但**对外分发以 tag 为准**：每次真实变更会打 `vYYYY.MM.DD-N`，tag 指向索引提交，`<tag>/index.json` 与 `<tag>/<path>` 自洽。
- `index.slim.json` 里每个技能带 `license`（SPDX 或 `NOASSERTION`）和 `bytes`；`files` 按 path 升序，用 `sorted(path, sha256)` 可复算 `bundle_sha256`。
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

顶层：`schema_version / generated_at / commit / counts{skills,plugins,catalog_plugins} / skill_count`（兼容旧字段），下面三个数组 `skills[] / plugins[] / catalog_plugins[]`（`connectors[]` 恒为空，连接器由应用侧维护）。

`skills[]`：

| 字段 | 说明 |
|---|---|
| `kind` | 固定 `skill` |
| `uid` | `<来源 slug>/<领域>/<技能>`，全局唯一，**去重/安装用这个** |
| `identifier` | `<领域>/<技能>`，人读短名；跨来源可能重复 |
| `source` | `koven`（自有）或 `vendor:<owner>/<repo>` |
| `trust_level` | `trusted`（自有）/ `community`（同步来的） |
| `category` | 领域，封闭集合（`docs/TAXONOMY.md`） |
| `subcategory` | 领域内细分类（`database`/`deploy`/`trading`/`chain`/`comms`/…），二级筛选用 |
| `description_zh` | 中文描述（机器翻译 + 词表，`translation.reviewed` 表示人工已抽查） |
| `tags_zh` | 中文标签 |
| `path` | 仓库内相对路径，如 `skills/meta/skill-authoring` |
| `tags` | 检索词，做关键词召回 |
| `files` | 技能包内全部相对路径（按同一 REF 逐个拉） |
| `bundle_sha256` | 技能包内容哈希，变化即代表需要更新 |
| `upstream` | 仅 vendors：`repo/path/commit/license` |

`plugins[]`：`name / description / path / version / skills[]（技能 identifier 引用）/ connectors[]（恒为空）/ mcp_servers[] / license / bytes / bundle_sha256`。

`catalog_plugins[]`（外部插件，只给指针不镜像代码）：

| 字段 | 说明 |
|---|---|
| `manifest` | `agent-plugins` / `hermes-legacy` / `unknown` |
| `manifest_path` | 清单文件相对插件根的路径：`plugin.json` / `plugin.yaml` / `.claude-plugin/plugin.json` |
| `portable` | **安装闸门**。`true` 当且仅当：`plugin.json`（Agent Plugins v1）存在、无 `plugin.yaml`、无 `__init__.py`、extensions 无 tools/servers/hooks/middleware/dashboard/desktop、capabilities 的 tools/hooks/middleware 为空 |
| `kind` | 领域内细分类（`database`/`deploy`/…），只用于二级筛选 |
| `contents` | `["skills"]` / `["skills","mcp"]` / `["native"]`，告诉市场这个包装了什么 |
| `install` | `{repo, sha(40 位), subdir}`，按 sha checkout |

## 三类资产的用法

- **技能**：命中后把目录整个拉下来放到客户端的 skills 目录（或只注入 `SKILL.md` 正文）。
- **插件**：`plugin.json` 里 `extensions["com.koven.manifest"].skills` 声明打包内容；直接装插件就等于装一批技能 + MCP。
- **目录插件**（`catalog_plugins[]`）：外部插件，`path` 为空，安装信息在 `install{repo,sha,subdir}`，按 sha checkout 即可，代码不在本仓库。

## 检索建议

1. 先用 `index.slim.json` 做关键词/BM25 召回（`name` 权重最高，其次 `tags`，再 `description`）。
2. 只把命中的技能正文注入上下文，不要全量注入。
3. `trusted` 优先；`community` 首次使用前应过一遍内容（`vendors/` 里存在 prompt-injection 风险，与 Hermes 的 `skills_guard` 同源问题）。

## catalog_plugins 的收录边界（2026-12-11 收紧）

- **只收 `portable=true`**：Agent Plugins v1（`plugin.json` + `skills/`，可选 `mcp.json`）。
  带 `plugin.yaml`、`extensions.servers/tools`、`__init__.py` 的一律不收录（原 43 个已剔除，
  名单见 `catalog/plugins.json` 的 `excluded_non_portable`）。
- **`category` 由 `catalog/classification.json` 人工判定**，不是从描述里猜的。
- **`featured` / `featured_why`**：20 个精选，按推荐顺序排在 `catalog_plugins` 最前面；
  市场可以只渲染 featured 或用它做首屏。

## 收录逻辑：按能力收，不镜像上游目录（2026-12-11 起）

上游插件目录里有大量「单个商家的商业闭环」（诊所广告、货运对账、LEGO 比价、游戏攻略……），
全量镜像会让市场变成一堆没人想装的条目。所以现在改成**白名单制**：

- `catalog/curation.json` 定义能力分组（search / memory / docs / browser / compute / security / …），
  每个能力 **最多 3 个**，官方/认证优先，社区件必须能说清「装完立刻能干的一件具体事」
- 不在白名单的插件**不收录**，但写进 `catalog/delisted.json` 留档（名字 + 档位 + 理由）
- 想加回：把名字写进 `curation.json` 对应能力的 `keep`，下次同步自动恢复
- 校验 `E054`：`catalog/plugins.json` 出现白名单外的条目直接红

当前：**69 个插件**（原 203 个 portable 中收录 69，剔除 43 个非 portable，未入选 134）。

索引里每个插件条目多两个字段：`capability`（能力分组）与 `capability_why`（这个能力干什么用），
市场可以按能力分组渲染，比按领域更贴合「我要让智能体会做什么」。

## 插件卡片需要的标签字段（2026-12-11 补）

每个 `catalog_plugins[]` 条目现在带：

| 字段 | 含义 | 示例 |
|---|---|---|
| `provides` | 声明式能力：`skills`/`mcp` 布尔，`commands`/`agents`/`tools`/`hooks` 计数 | `{"skills":true,"mcp":true,"tools":0,"hooks":0}` |
| `env` | 运行前需要的环境变量名（只是名字，不是值） | `["TAVILY_API_KEY"]` |
| `requires_hermes` | 依赖的宿主版本区间（我们只做展示，不参与安装判定） | `">=0.22.0"` |

注意：`portable=true` 的定义本身就不含 tools/hooks，所以**收录范围内这两个计数恒为 0**。
截图里「工具 2 / 钩子 1」来自需要宿主运行时的插件，那类已被 `E053` 挡在门外。
真正有信息量的是 `env`（69 个插件里 7 个需要 API key）。

## 技能来源（2026-12-11 扩充）

`hermes-builtin`：`NousResearch/hermes-agent` 的 `skills/` 目录（内置技能），
与 `hermes-official`（`optional-skills/`）互补。补进来的主要是 Claude 家族与通用开发技能：

`claude-code`、`codex`、`computer-use`、`claude-design`、`popular-web-designs`、`p5js`、
`humanizer`、`manim-video`、`songwriting-and-ai-music`、`youtube-content`、`obsidian`、
`google-workspace`?、`microsoft-office`、`arxiv`、`grounded-citations`、`github`、
`systematic-debugging`、`test-driven-development`、`requesting-code-review`、`simplify-code`、
`spike`、`dogfood`、`codebase-inspection`、`sdlc-review`、`maps`、`himalaya`、`email-inbox-triage`

排除：`hermes-agent`（Hermes 自身运维）、`apple-*`（macOS 专属）、`pdf`（与 Anthropic 版重复）。
