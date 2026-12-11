# 领域分类（category）

`category` **只表示领域**，来源单独用 `source` / `uid` 表达。市场按领域筛、按来源标，两个维度不再混在一个字段里。

## 为什么

早期把来源名写进 category（`anthropic-skills/pdf`、`hermes-official/dcf-model`），结果：

- 按领域筛要维护一张"来源 → 领域"的映射表；
- 同一个技能换了来源，URL / 安装路径就变；
- 两个来源提供同类技能时，领域信息反而丢了。

现在 `vendors/<owner>__<repo>/<领域>/<技能>/`，`source` 记 `vendor:<owner/repo>`，`uid` = `<slug>/<领域>/<技能>` 保证全局唯一。

## 领域表（封闭集合，`skillfmt.DOMAINS`）

| 领域 | 放什么 |
|---|---|
| `documents` | PDF/Word/Excel/PPT、文档协作与抽取 |
| `engineering` | 代码、调试、重构、CI、MCP 服务端、通用开发 |
| `devops` | 容器、部署、隧道、运维监控 |
| `web` | 前端、页面生成、浏览器自动化、站点发布 |
| `data` | 数据处理、Notebook、SQL 查询 |
| `ml` | 训练、推理、量化、模型评估 |
| `research` | 检索、论文、RSS/抓取、OSINT、情报 |
| `finance` | 估值建模、财报、股票、预测市场 |
| `payments` | 支付、账单、订阅 |
| `web3` | 链、钱包、DeFi、合约（含 Hyperliquid/Solana） |
| `design` | 视觉体系、品牌、主题、画布 |
| `creative` | 图像/视频/艺术生成、创意发想 |
| `media` | 音视频处理、GIF、播客 |
| `communication` | 写作规范、沟通框架、对外文案 |
| `productivity` | 笔记、看板、日程、个人知识库 |
| `email` | 邮箱收发与整理 |
| `security` | 凭据管理、取证、渗透、反侦察 |
| `agents` | agent 编排、子代理、CLI 代理接入 |
| `testing` | QA、可用性测试、端到端验证 |
| `social` | 社交平台读取与发布 |
| `gaming` | 游戏相关 |
| `health` | 健康与训练 |
| `smarthome` | 智能家居 |
| `meta` | 维护本仓库自身的技能（写作、发布流程） |
| `other` | 兜底，正常不该出现 |

## 上游目录怎么映射

`skillfmt.DOMAIN_ALIASES` 把上游目录名归一到上表：

`blockchain→web3`、`software-development→engineering`、`web-development→web`、`data-science→data`、`mlops→ml`、`autonomous-ai-agents→agents`、`dogfood→testing`、`note-taking→productivity`、`social-media→social`、`smart-home→smarthome`。

扁平目录的上游（anthropics/skills）没有领域子目录，在 `sources.json` 的 `category_map` 里按技能名逐个指定。

## 外部插件目录的分类

`catalog/plugins.json` 里的插件来自 Hermes 目录，上游自己有一套粗分类（`tools`、`desktop`、`platform`、`models`、`memory`、`voice`…）。入库时用 `skillfmt.CATALOG_DOMAIN_MAP` 归一到同一张领域表，**原始值保留在 `upstream_category`**，方便回溯：

| 上游 | 领域 |
|---|---|
| `tools` / `platform` / `automation` | `engineering` |
| `desktop` | `productivity` |
| `models` | `ml` |
| `memory` | `agents` |
| `voice` | `media` |
| `web` | `web` |
| `general` | `other` |

### 领域内的细分类：`kind`

`category` 回答"哪个领域"，`kind` 回答"这一领域里是干什么的"，供市场做二级筛选。由 `name + title + description` 关键词匹配（`sync_plugin_catalog.FINE_KINDS`，先匹配先赢，启发式）：

`finance-modeling`、`trading`、`chain`、`research`、`testing`、`agents`、`database`、`deploy`、`monitoring`、`payments`、`design`、`docs`、`comms`、`search`、`browser`、`media`、`analytics`、`security`、`ai-models`、`storage`、`devtools`、`productivity`、`marketing`、`other`。

技能和插件都用同一个 `subcategory` 字段（技能的来自 name+description+tags，插件的来自同一套关键词）；关键词按**词边界**匹配，所以 `research` 不会被 `search` 吃掉、`login` 不会命中 `log`。

启发式会有误判（例如名字里带 "test" 的部署工具会落到 `devtools`）。要纠正就在 `FINE_KINDS` 里调关键词，或在 `catalog/plugins.json` 上人工覆盖后重新生成索引——`kind` 不参与任何安装判断，只是筛选项。

## 加新领域的规则

先证明现有领域装不下（`other` 里有 ≥3 个同类技能），再把名字加进 `skillfmt.DOMAINS` 和本表。领域只增不改名——改名会打断下游的筛选配置。

## 插件领域以人工判定表为准

插件描述是**营销文案**，关键词匹配会误判：`plagio` 说 "the real design of any website"（网站→代码），
`interview-prep-coach` 说 "designed for interview prep"，都会被算成 `design`。

所以插件的 `category`/`subcategory` 只认 `catalog/classification.json`（`name → [领域, 子类]`），
不走关键词。新增插件时在那里补一行；缺项会落回关键词并在同步时打印 `[warn]`。

- `design` 只表示 **UI/视觉/产品设计**（目前仅 `ux3-product-design-harness`）
- 新增长尾子类：`travel`（旅行/物流）、`shopping`（购物/零售）、`education`（教育/考试）
- `catalog/plugins.json` **不收录需要宿主专属运行时的插件**（`plugin.yaml`、`extensions: servers/tools`、
  `__init__.py`）。校验器 `E053` 硬拦——Koven 只用声明式能力，装完只能用一部分的插件没有收录价值。
- `catalog/featured.json` 是精选清单（20 个），只影响排序与 `featured` 标记，不增删内容。
