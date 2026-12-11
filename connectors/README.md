# connectors/

每个目录是一个 MCP 连接器，两个文件：

- `connector.json` —— 目录页要的元数据：`slug / name / description / category / transport / auth / vendor / docs / verified_at / tags`（远程再加 `url`，stdio 加 `command`）。
- `mcp.json` —— 可直接合并进客户端配置的 server 定义（`$schema` 用 Agent Plugins 的 mcp schema，`mcpServers` 里只有一个键，且等于 slug）。

## 收录标准

1. 官方文档里有明确端点（`verified_at` 记核验日期）。
2. 端点走 HTTPS；本地 CLI 型的用 `stdio` + `command`。
3. 认证方式写清：`oauth`、`api-key` 或 `oauth|api-key`。凭证永远不进仓库。
4. 查不到端点就不收——**不许凭记忆填 URL**，配置写错比没有更糟。

## 现有清单

| slug | 分类 | 传输 | 认证 | 端点 |
|---|---|---|---|---|
| notion | productivity | streamable-http | oauth | `https://mcp.notion.com/mcp` |
| linear | engineering | streamable-http | oauth | `https://mcp.linear.app/mcp` |
| stripe | payments | streamable-http | oauth \| api-key | `https://mcp.stripe.com` |
| sentry | engineering | streamable-http | oauth | `https://mcp.sentry.dev/mcp` |
| supabase | engineering | streamable-http | oauth | `https://mcp.supabase.com/mcp` |
| vercel | engineering | streamable-http | oauth | `https://mcp.vercel.com` |
| neon | engineering | stdio | oauth \| api-key | `npx -y neon@latest mcp` |

## 和 Hermes「连接应用」的关系

Hermes 桌面端那一屏（Cloudflare / Vercel / Supabase / Notion…）是 Nous portal 托管的连接器目录，点"连接"走 OAuth 拿凭证、工具调用经网关转发——那是**托管服务**，不是技能仓库能提供的东西。

本目录给的是**可移植的等价物**：MCP server 定义 + 元数据。任何支持 MCP 的客户端把 `mcp.json` 合并进去就能用；OAuth 由客户端自己走（Claude Code、Cursor、Codex 都支持）。
