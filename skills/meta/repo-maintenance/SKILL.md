---
name: repo-maintenance
description: "Operate koven-skills: sync upstream, validate, rebuild index, publish."
version: 1.0.0
author: Koven
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [skills, ops, sync, upstream, index, ci, release, vendoring]
    category: meta
    related_skills: [skill-authoring]
---

# Repo Maintenance (koven-skills)

这个仓库是**技能来源**，不是一个技能集合：它的产物是 `index.json`，技能文件只是索引背后的事实。任何维护动作都要保证「索引与目录一致」。

## When to Use

- 要给应用接入新一批技能（加一个上游来源）。
- CI 报「索引过期」/ 校验失败。
- 需要审计某个技能的来源与改动。
- NOT for：写单个技能正文（用 `skill-authoring`）。

## Workflow：接一个新的上游来源

1. 确认 license 允许再分发（MIT/Apache-2.0/CC-BY 可；proprietary 不行）。
2. 在 `sources.json` 加一条：
   ```json
   {"slug": "openai-skills", "repo": "openai/skills", "path": "skills/.curated",
    "category": "", "license": "MIT", "trust_level": "trusted", "enabled": true,
    "include": ["*"], "exclude": ["*internal*"]}
   ```
   `category` 留空表示沿用上游子目录名。
3. 先干跑：`python3 scripts/sync_upstream.py --only openai-skills --dry-run`
4. 实拉：`python3 scripts/sync_upstream.py --only openai-skills`
5. 校验 + 重建：`python3 scripts/validate.py && python3 scripts/build_index.py`
6. 抽查 2 个技能的 `UPSTREAM.json`（repo/path/commit 对不对）+ 抽读 SKILL.md 是否真能用。
7. 提交：`git add -A && git commit -m "vendor(<slug>): <n> skills @ <sha>" && git push`

## Workflow：日常改动

```bash
python3 scripts/validate.py --strict      # 0 error / 0 warning
python3 scripts/build_index.py            # 重建 index.json / index.slim.json
python3 scripts/build_index.py --check    # 确认与目录一致（CI 同款）
python3 scripts/export.py --client all --check   # 确认各客户端导出没坏
```

## Workflow：加一个插件 / 连接器

插件（Agent Plugins 1.0.0）：

1. `plugins/<name>/plugin.json`，`$schema` 必须是 `https://agent-plugins.org/schemas/1.0.0/plugin.schema.json`，`name` 等于目录名。
2. 用 `extensions["com.koven.manifest"]` 声明 `{"skills": ["<category>/<name>", ...], "connectors": ["<slug>", ...]}`，引用必须真实存在（校验器会拦 E036/E037）。
3. 不要往插件目录里复制技能：导出时 `scripts/export.py` 按引用把技能打进去，canonical 只有一份。

连接器：

1. 先查官方文档拿到端点，`docs` 填那个页面，`verified_at` 填你核对的日期。
2. `connectors/<slug>/connector.json`（元数据）+ `mcp.json`（`$schema` = agent-plugins mcp schema，`mcpServers` 只有一个键且等于 slug）。
3. 远程端点必须 `https://`；stdio 用 `command` + `args`。**查不到端点就不要加**，别凭记忆填 URL。

## Workflow：同步 Hermes 插件目录

```bash
python3 scripts/sync_plugin_catalog.py            # official + verified（默认）
python3 scripts/sync_plugin_catalog.py --tier community   # 放开社区档（2900+，慎用）
```

它只写 `catalog/plugins.json`（repo + 40 位 sha + 元数据），**不搬插件代码**。sha 必须是 40 位小写，分支/tag/短 sha 会被校验器拒（E054），和 Hermes 目录的准入规则一致。

## 关键设计约束（改脚本前先读）

- **索引由脚本生成**，字段与 Hermes `skills-index.json` 对齐：`name/description/source/identifier/trust_level/path/tags/extra` 兼容，额外带 `category/bundle_sha256/files/upstream`。手改索引等于制造漂移。
- **identifier = `<category>/<name>`**，全局唯一；`vendors/` 里的 category 是上游子目录名，所以同名技能在不同来源下不会互相覆盖。
- **`bundle_sha256`** 是「文件路径 + 每个文件 sha256」排序后的哈希：内容变它也变，可直接当版本号做增量更新。
- **sync 按 commit sha 固定内容**，文件走 `raw.githubusercontent.com/<repo>/<sha>/<path>`：可复现、不耗 API 配额。
- **sync 不删文件**：上游删掉的技能会残留，需要靠 `UPSTREAM.json` 比对后手工 `git rm`。批量清理前先 `--dry-run`。
- **trust_level**：`koven` 手写 = `trusted`，`vendors/` = `community`。应用侧应先装 trusted，community 按需。

## Pitfalls

- GitHub 未登录时 API 限流 60 次/小时 → `gh auth login` 或设 `GITHUB_TOKEN`。raw 拉取不受此限，但 tree/commit 查询受限。
- 上游把技能放在 `skills/<name>/` 之外（如 `.claude/skills/`）→ 改 `path`，不要改脚本。
- 中文正文的技能在 `description` 里写了句号/引号 → 必须整行加引号，否则 YAML 解析失败，CI 会报 E001/E005。
- 一次同步几百个技能会撑大仓库 → 用 `include`/`exclude` 白名单，只收真正要用的。

## Verification

```bash
python3 scripts/build_index.py --check && python3 scripts/validate.py --strict
python3 -c "import json;d=json.load(open('index.json'));print(d['skill_count'], d['commit'])"
```

## References

- 来源清单：`sources.json`
- 索引消费方契约：`docs/CONSUMING.md`
