# koven-skills

给智能体应用用的**能力来源仓库**：技能（skills）和插件（plugins）各一份 canonical 内容，下发给各家 agent 客户端。MCP 连接器由应用侧维护，不在本仓库。产物是两份机器可读索引：

| 文件 | 用途 | 体积 |
|---|---|---|
| `index.slim.json` | 检索用（name / description / tags / path / bundle_sha256） | 小 |
| `index.json` | 完整索引（含文件清单、license、upstream 溯源、MCP 定义） | 中 |

字段与 Hermes 的 `skills-index.json` 对齐，迁移成本接近零。消费方式见 [docs/CONSUMING.md](docs/CONSUMING.md)，各家格式差异见 [docs/FORMATS.md](docs/FORMATS.md)。

仓库是 **public** 的，索引和内容都能直接拉：

```bash
curl -sL https://raw.githubusercontent.com/dpan95530-cell/koven-skills/main/index.slim.json
```

## 两类资产

| 资产 | 位置 | 标准 | 干什么 |
|---|---|---|---|
| 技能 | `skills/<category>/<name>/SKILL.md` | [Agent Skills](https://agentskills.io/specification) | 按需加载的操作手册 |
| 插件 | `plugins/<name>/plugin.json` | [Agent Plugins 1.0.0](https://agent-plugins.org/) | 把一组技能打包成一个可安装单元 |

技能的**发现**靠索引，**加载**靠客户端扫目录，所以索引是静态产物、仓库就是数据库、CI 就是索引器——没人需要手写每一个技能。

## 内容从哪来（解决「不可能手写每个技能」）

| 层 | 位置 | 写法 | trust |
|---|---|---|---|
| 自有 | `skills/<category>/<name>/` | 手写，覆盖你家领域（web3 / 交易 / 你的产品） | `trusted` |
| 聚合 | `vendors/<owner>__<repo>/<领域>/<name>/` | 脚本从上游拉，按 commit 固定，带 `UPSTREAM.json` | `community` |
| 生成 | 同上 | 由文档/API spec/一次真实任务产出，agent 起草 + 人 review | 按来源定 |

上游来源清单在 `sources.json`（白名单 `include`，只收 MIT/Apache 且真有用的）。目前聚合：`anthropics/skills`（14 个文档/设计/工程技能）+ `NousResearch/hermes-agent optional-skills`（89 个：区块链、金融建模、开发调试、研究、安全、创意）。

## 分类模型：领域 / 来源 / uid

三个维度分开，别混：

| 字段 | 含义 | 例子 |
|---|---|---|
| `category` | **领域**，封闭集合（`docs/TAXONOMY.md`） | `documents`、`finance`、`web3` |
| `source` | 来源，溯源用 | `koven`、`vendor:anthropics/skills` |
| `uid` | `<来源 slug>/<领域>/<技能>`，全局唯一，安装/去重的键 | `anthropic-skills/documents/pdf` |
| `identifier` | `<领域>/<技能>`，人读的短名；**跨来源可能重复** | `documents/pdf` |

`vendors/` 下的目录就是 `<领域>/<技能>/`，所以看目录树就能按领域浏览；来源信息在 `UPSTREAM.json` 和 `source` 里。领域表与映射规则见 [docs/TAXONOMY.md](docs/TAXONOMY.md)。外部插件目录（`catalog_plugins[]`）也走同一套领域，上游的粗分类留在 `upstream_category`。

**领域内还有一层 `subcategory`**（18 个值：`database`/`deploy`/`monitoring`/`devtools`/…），由 name+description+tags 关键词推导，用来解决"engineering 一个大类装下全部工程类内容"的问题——市场可以按 `category=engineering & subcategory=database` 筛。当前分布：engineering 60.1%（内部最大子类 comms=24，占全体 7%）、creative 7.4%、web 5.9%、agents 4.5%、ml 2.8%、finance 2.5%。

**中文字段**：每个技能和插件都有 `description_zh` + `tags_zh`（机器翻译，术语走词表），CI 校验非空；`i18n/zh.json` 存译文与人工抽查标记，见 [docs/I18N.md](docs/I18N.md)。

## 能不能直接用 Hermes 的插件

能，而且不用镜像代码。Hermes 的插件本身就是 **Agent Plugins 1.0.0**：一个 `plugin.json`（`$schema` 指向 agent-plugins.org），私有能力放在 `extensions["com.nousresearch.hermes"]`。它的官方目录 `NousResearch/hermes-agent` 的 `plugin-catalog/` 里每条都是"仓库 + 40 位 commit sha"的精确 pin，安装就是 checkout 那个 sha。

所以本仓库做的是**目录同步**，不是源码搬运：

```bash
python3 scripts/sync_plugin_catalog.py      # 产出 catalog/plugins.json
```

- 只收 `official` + `verified` 两档（当前 49 个），`community` 有 2900+ 条，噪声太大，按需用 `--tier community` 再开。
- 每条含 `repo / sha / subdir / category / version / docs_url / capabilities{tools,hooks,requires_env}`，安装端按 sha 拉，天然可复现、也可审计。
- **形态已验证**：49 个里 14 个是可移植的 Agent Plugins（`plugin.json`，Claude Code / Codex / Cursor 也能装），35 个是 Hermes 专有形态（`plugin.yaml` + Python 代码，只有 Hermes 能跑）。`catalog_plugins[].manifest` / `.portable` 标了这个，应用侧别把 legacy 的推给别的客户端。
- 校验器强制 sha 为 40 位小写（分支、短 sha、tag 一律拒绝），和 Hermes 目录的准入规则一致。
- 导出到各客户端时，这批会以 `plugins-catalog.json` 出现，标注"按 repo + sha 安装，代码不镜像"。

## 下发给哪个客户端

```bash
python3 scripts/export.py --client all --out dist
```

| client | 产出 |
|---|---|
| `hermes` | `skills/<category>/<name>/` + `plugins/<name>/plugin.json` |
| `claude-code` | `.claude/skills/<name>/` + `.claude-plugin/plugins/<name>/` + `.mcp.json` |
| `codex` | `.agents/skills/<name>/` + `.codex-plugin/plugins/<name>/` + `.agents/plugins/marketplace.json` + `.codex/config.toml` |
| `cursor` | `.cursor/skills/<name>/` + `.cursor/mcp.json` |
| `agents-md` | 单个 `AGENTS.md` 路由表 + `mcp.json` |
| `mcp` | 合并后的 `mcp.json` |

转换逻辑都在 `scripts/export.py`，加客户端只需加一个 `export_<client>` 函数。

## 目录

```
skills/<category>/<name>/SKILL.md           自有技能
vendors/<owner>__<repo>/<领域>/<name>/    聚合技能（必须带 UPSTREAM.json）
plugins/<name>/plugin.json                  插件清单（Agent Plugins 1.0.0）
templates/SKILL.md.tmpl                     新技能模板
sources.json                                上游来源清单（白名单）
scripts/skillfmt.py                         frontmatter 解析 / bundle 哈希（零依赖）
scripts/build_index.py                      生成 index.json + index.slim.json
scripts/validate.py                         CI 校验（技能/插件/连接器）
scripts/sync_upstream.py                    从上游聚合（按 commit，pinned）
scripts/export.py                           按客户端导出
scripts/new_skill.py                        脚手架
docs/FORMATS.md                             各家 agent 格式对照（技能/插件/连接器）
docs/CONSUMING.md                           应用侧接法 + 索引字段契约
```

## 常用命令

```bash
python3 scripts/new_skill.py --category web3 --name near-intents --description "Use when ..."
python3 scripts/validate.py --strict
python3 scripts/build_index.py
python3 scripts/build_index.py --check              # CI：索引是否与目录一致
python3 scripts/sync_upstream.py --dry-run          # 干跑聚合
python3 scripts/sync_upstream.py --only hermes-official
python3 scripts/export.py --client all --out dist   # 按客户端导出
python3 scripts/sync_plugin_catalog.py               # 同步 Hermes 插件目录
bash scripts/maintain.sh                             # 一键：同步+校验+重建+提交+推送
```

## 谁来维护

仓库由 Hermes 自动维护：cron `koven-skills 每周维护`（每周一 09:00 Asia/Shanghai）跑 `scripts/maintain.sh`，同步上游技能与插件目录、校验、重建索引、自检导出，通过后自动提交推送，然后验证 CI 并把结果投到 Inbox。失败会自动回滚到 main、不留半成品。

人工介入只需要做一件事：看报告里"需要人决策"的部分（license、被 too_large 跳过的技能、要新开的上游来源）。

## CI

- `ci.yml`：每次 push/PR 跑 `validate --strict` + `build_index --check` + `export --check`。索引过期、校验失败、导出报错都直接红。
- `sync.yml`：每周一 + 手动触发，拉 `sources.json` 里 enabled 的来源，重建索引后开 PR 到 `automation/upstream-sync` 分支，由你审。

## 发布 / 锁版本

每次真实变更都由 `scripts/maintain.sh` 打一个 tag（`vYYYY.MM.DD-N`）。**tag 是对外唯一认可的稳定引用**：`<tag>/index.json` 与 `<tag>/<内容路径>` 一定自洽。

```bash
git tag -a v2026.12.11-1 -m "skills snapshot"     # maintain.sh 会自动做
```

`index.json.commit` 记的是**完整 40 位 sha**，指向"只含内容、不含索引"的那次提交——该 sha 下 `files` 里的路径都存在，可以直接按它拉；但客户端仍建议以 tag 为准。

## 约定

- `index.json` / `index.slim.json` **永不手改**，只由脚本生成。
- 技能目录名 = frontmatter `name`；`identifier = <category>/<name>` 全局唯一。
- 插件用 Agent Plugins 1.0.0 的 `plugin.json`，`extensions["com.koven.manifest"]` 声明打包哪些技能/连接器。
- 连接器（MCP）不在本仓库维护——应用侧自己管；各家配置键名差异仍记录在 `docs/FORMATS.md` 备查。
- `vendors/` 只收 license 允许再分发的上游技能，原文 license 保留在 `UPSTREAM.json`。
- 正文写「必须照做的东西」，细节沉到 `references/`。
