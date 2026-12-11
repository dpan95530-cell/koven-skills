# plugins/

每个目录一个插件，遵循 [Agent Plugins 1.0.0](https://agent-plugins.org/)：一个 `plugin.json` 清单，技能和 MCP 通过引用组合，**不复制内容**。

```json
{
 "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
 "name": "koven-starter",
 "version": "0.1.0",
 "description": "…",
 "author": {"name": "Koven"},
 "license": "MIT",
 "keywords": ["…"],
 "extensions": {
  "com.koven.manifest": {
   "skills": ["meta/skill-authoring", "meta/repo-maintenance"],
   "connectors": ["notion", "linear"]
  },
  "com.nousresearch.hermes": { "skills": ["…"], "connectors": ["…"] }
 }
}
```

- `com.koven.manifest` 是本仓库的约定（`skills` 用技能 identifier，`connectors` 用连接器 slug）。
- `com.nousresearch.hermes` 是 Hermes 的命名空间，内容保持一致，方便它直接读。
- 真正的组装在 `scripts/export.py`：导出到 Claude Code / Codex 时会把引用的技能拷进插件的 `skills/`，并生成对应客户端的清单文件名（`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`）。

## 现有插件

| 插件 | 打包技能 | 打包连接器 |
|---|---|---|
| `koven-starter` | `meta/skill-authoring`、`meta/repo-maintenance` | notion、linear |
| `koven-docs` | `anthropic-skills/pdf`、`docx`、`skill-creator` | — |
| `koven-eng` | — | sentry、vercel、supabase、stripe、neon |
