# 各家 agent 的技能/插件/连接器格式（2026-12 实况）

一句话结论：**技能格式已经收敛，差异只在"放哪里"和"插件清单叫什么"**。所以本仓库只维护一份 canonical 内容，`scripts/export.py` 负责转成各家要的形状。

## 技能（Agent Skills 标准）

规范：<https://agentskills.io/specification>（2026-10 由 Anthropic 捐给 Agentic AI Foundation）。一个技能 = 一个目录 + `SKILL.md`：

```
<name>/
├── SKILL.md          # 必需：YAML frontmatter + Markdown 正文
├── scripts/          # 可选：可执行代码
├── references/       # 可选：按需加载的详细资料
└── assets/           # 可选：模板/图片/数据
```

frontmatter 规范字段只有 6 个：`name`（≤64，小写+连字符，必须等于目录名）、`description`（≤1024）、`license`、`compatibility`（≤500）、`metadata`（自由键值）、`allowed-tools`（实验性）。**规范之外的字段各家客户端会拒收或忽略**——本仓库的额外信息全部塞进 `metadata` 和索引文件，不污染 frontmatter。

加载策略是渐进披露：启动只读 `name`+`description`（~100 token），命中才加载正文（建议 <500 行），`references/` 再按需读。

### 各家技能目录

| 客户端 | 项目级 | 用户级 | 备注 |
|---|---|---|---|
| Hermes | `<hermes_home>/skills/<category>/<name>/SKILL.md` | 同左（profile 隔离） | 递归扫描，支持分类子目录 |
| Claude Code | `.claude/skills/<name>/SKILL.md` | `~/.claude/skills/` | 插件里的技能在插件目录下 |
| Codex | `.agents/skills/<name>/SKILL.md` | `~/.agents/skills/` | `~/.codex/skills` 仍读但已弃用 |
| Cursor | `.cursor/skills/`、`.agents/skills/` | `~/.cursor/skills/`、`~/.agents/skills/` | 还兼容读 `.claude/skills`、`.codex/skills` |
| 通用 | `.agents/skills/` | `~/.agents/skills/` | 跨工具共享目录，优先选它 |

调用方式差异：Claude/Codex 用 `/name` 或 `$name`，Cursor 用 `/name` 或 `@name`，Hermes 自动按 description 匹配。

## 插件（Agent Plugins 1.0.0）

规范：<https://agent-plugins.org/>（TSC 含 Amazon / Cursor / Microsoft / OpenAI / Vercel）。可移植包结构：

```
my-plugin/
├── plugin.json      # 必需：$schema + name + 可选元数据 + extensions
├── skills/          # 可选：Agent Skills 格式的技能
├── mcp.json         # 可选：MCP 服务器（stdio / streamable-http / sse）
└── com.example.x/   # 客户端私有扩展（反向域名命名空间）
```

`plugin.json` 只认这些顶层字段：`$schema`、`name`、`version`、`description`、`author{name,email,url}`、`homepage`、`repository`、`license`、`keywords`、`extensions`。**Hermes 用的就是这个 schema**（`https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`），Hermes 私有内容放在 `extensions["com.nousresearch.hermes"]`。

各家插件清单文件名不一样：

| 客户端 | 清单 | 市场/索引文件 |
|---|---|---|
| 通用（Agent Plugins） | `plugin.json` | — |
| Hermes | `plugin.json`（+ 旧版 `plugin.yaml`） | `plugin-catalog/<name>.yaml`（含 40 位 SHA pin） |
| Claude Code | `.claude-plugin/plugin.json` | 插件市场 JSON |
| Codex | `.codex-plugin/plugin.json` | `.agents/plugins/marketplace.json` |

## 连接器（MCP）

> 本仓库**不维护**连接器（应用侧自己管）；下面这张表保留作格式参考。

Hermes 的"连接应用"（Cloudflare / Vercel / Supabase / Notion 那一屏）**不是技能仓库提供的内容**，而是 Nous portal 托管目录 `/api/v1/connectors/catalog` 里的托管 MCP 连接器：每条含 slug、名称、分类、工具清单、OAuth 授权，点"连接"走 OAuth 拿到账号凭证，工具调用经网关转发。

自建应用要等价能力，就用 MCP server 定义，落到各家配置文件：

| 客户端 | 配置文件 | 键 | 备注 |
|---|---|---|---|
| 通用（Agent Plugins） | `mcp.json` | `mcpServers` | `type`: `stdio` / `streamable-http` / `sse` |
| Claude Code | `.mcp.json` | `mcpServers` | `type`: `http`（不是 `streamable-http`） |
| Cursor | `.cursor/mcp.json` | `mcpServers` | 同上，支持 `${env:NAME}` 插值 |
| Codex | `~/.codex/config.toml` | `[mcp_servers.<name>]` | `url` 或 `command`+`args` |
| Gemini CLI / Antigravity | `~/.gemini/config/mcp_config.json` | `mcpServers` | 远程用 `serverUrl` 字段 |
| VS Code / Copilot | `.vscode/mcp.json` | `servers` | 键名不是 `mcpServers` |

本仓库 `connectors/<slug>/` 存两样东西：`connector.json`（目录页要的元数据：名称/描述/分类/认证方式/官方文档/核验日期）和 `mcp.json`（可直接合并进客户端配置的 server 定义）。**只收能在官方文档里查到端点的**，`verified_at` 记录核验日期，避免抄到过期 URL。

## 为什么这样设计

- 技能只写一份 → 各客户端拷贝即可（连内容都不用转）。
- 插件只写一份 `plugin.json`（Agent Plugins 形状）→ 导出时复制成 `.claude-plugin/`、`.codex-plugin/` 名字，并把引用的技能打进 `skills/`。
- 连接器只写一份 `mcp.json` + 元数据 → 导出时合并成各家的键名/传输名。

真正的转换逻辑全在 `scripts/export.py`，新增客户端只需要加一个 `export_<client>` 函数 + 一条 `EXPORTERS` 映射。
