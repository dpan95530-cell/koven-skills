# koven-skills

给智能体应用用的**技能来源仓库**（skill source），不是文档站。产物是两份机器可读索引：

| 文件 | 用途 | 体积 |
|---|---|---|
| `index.slim.json` | 检索用（name / description / tags / path / bundle_sha256） | 小 |
| `index.json` | 完整索引（含文件清单、license、upstream 溯源） | 中 |

字段与 Hermes 的 `skills-index.json` 对齐，迁移成本接近零。消费方式见 [docs/CONSUMING.md](docs/CONSUMING.md)。

仓库是 **public** 的，索引和技能文件都能直接拉：

```bash
curl -sL https://raw.githubusercontent.com/dpan95530-cell/koven-skills/main/index.slim.json
```

## 为什么是这个结构（Hermes 机制拆解）

分析对象：Hermes Agent 的技能子系统（107,771 条索引，实测数据）。

1. **技能 = 目录 + `SKILL.md`**，YAML frontmatter 至少 `name` + `description`，可选 `metadata.hermes.tags/category/homepage`。加载器递归扫描 `skills/<category>/<name>/SKILL.md`，正文按需注入，`references/` `scripts/` `templates/` `assets/` 同级存放。
2. **发现走集中式静态索引**，不是每次搜 GitHhub：`https://hermes-agent.nousresearch.com/docs/api/skills-index.json`（`version/generated_at/skill_count/skills[]`），客户端缓存 6 小时、失败时降级到过期缓存。单条记录字段：`name/description/source/identifier/trust_level/repo/path/tags/extra`。
3. **多来源 + 信任分级**：每个来源一个 adapter（官方 / GitHub / skills.sh / ClawHub / LobeHub / browse.sh），`trust_level` 三档 `builtin > trusted > community`，按 `identifier` 去重时保留高信任的一份。
4. **安装是安全流程**：下载 bundle → 隔离区 → 静态扫描（`skills_guard`：密钥、prompt injection、路径穿越）→ 内容哈希 → 写 lock 文件（`installed[identifier] = {path, sha, source}`）→ 落到 `skills/`。
5. **自定义来源 = tap**：`{"repo": "owner/repo", "path": "skills/"}` 存进 `skills/.hub/taps.json`，即把一个 GitHub 仓库变成可搜索来源。

**结论**：索引是静态产物 + 技能是普通文件 + 信任分级按来源区分。所以不需要“手写每一个技能”，也不需要自建服务——仓库本身就是数据库，CI 就是索引器。

## 三种技能来源（解决「不可能手写每个技能」）

| 层 | 位置 | 写法 | trust |
|---|---|---|---|
| 自有 | `skills/<category>/<name>/` | 手写，覆盖你家领域（web3 / 交易 / 你的产品） | `trusted` |
| 聚合 | `vendors/<owner>__<repo>/<category>/<name>/` | 脚本从上游拉，按 commit 固定，带 `UPSTREAM.json` | `community` |
| 生成 | 同上 | 由文档/API spec/一次真实任务产出，agent 起草 + 人 review | 按来源定 |

手写只花在**你家独有的知识**上；通用能力靠聚合；重复出现的任务由 agent 起草技能再由你审。

## 目录

```
skills/<category>/<name>/SKILL.md          自有技能
skills/<category>/<name>/{references,scripts,templates,assets,examples}/
vendors/<owner>__<repo>/<category>/<name>/  聚合技能（必须带 UPSTREAM.json）
templates/SKILL.md.tmpl                     新技能模板
sources.json                                上游来源清单
scripts/skillfmt.py                         frontmatter 解析 / bundle 哈希（零依赖）
scripts/build_index.py                      生成 index.json + index.slim.json
scripts/validate.py                         CI 校验（命名/链接/体积/密钥/脚本语法）
scripts/sync_upstream.py                    从上游聚合（按 commit，pinned）
scripts/new_skill.py                        脚手架
docs/CONSUMING.md                           应用侧接法 + 索引字段契约
```

## 常用命令

```bash
python3 scripts/new_skill.py --category web3 --name near-intents --description "Use when ..."
python3 scripts/validate.py --strict
python3 scripts/build_index.py
python3 scripts/build_index.py --check          # CI：索引是否与目录一致
python3 scripts/sync_upstream.py --dry-run      # 干跑聚合
python3 scripts/sync_upstream.py --only anthropic-skills
```

## CI

- `ci.yml`：每次 push/PR 跑 `validate --strict` + `build_index --check`。索引过期或校验失败直接红。
- `sync.yml`：每周一 + 手动触发，拉 `sources.json` 里 enabled 的来源，重建索引后开 PR 到 `automation/upstream-sync` 分支，由你审。

## 发布 / 锁版本

应用侧要「同一次索引 + 同一批技能文件」，锁版本用 tag：

```bash
git tag -a v2026.12.11 -m "skills snapshot" && git push --tags
```

`index.json` 顶部的 `commit` 只是构建时的 HEAD（首次构建可能为空），**tag 才是稳定引用**。

## 约定

- `index.json` / `index.slim.json` **永不手改**，只由脚本生成。
- 技能目录名 = frontmatter `name`；`identifier = <category>/<name>` 全局唯一。
- `vendors/` 只收 license 允许再分发的上游技能，原文 license 保留在 `UPSTREAM.json`。
- 正文写「必须照做的东西」，细节沉到 `references/`。
