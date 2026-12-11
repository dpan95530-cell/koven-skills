---
name: skill-authoring
description: "Write or update a skill in koven-skills: layout, frontmatter, validation."
version: 1.0.0
author: Koven
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [skills, authoring, frontmatter, skill-md, repo, ci, index]
    category: meta
    homepage: https://github.com/dpan95530-cell/koven-skills
    related_skills: [repo-maintenance]
---

# Skill Authoring (koven-skills)

写技能不是写文档：一个技能存在的唯一理由是**让智能体下一次遇到同类任务时少走弯路**。正文只放「必须照做的东西」，细节沉到 `references/`。

## When to Use

- 要新增/修改本仓库里的技能。
- 把一个跑通过的流程（踩过坑、验证过）固化成技能。
- 审查一个技能是否够格进索引（只看 description 好看不算）。
- NOT for：从上游仓库整包搬运技能（用 `repo-maintenance` 的 sync 流程）。

## Repository Contract

```
skills/<category>/<skill>/SKILL.md     手写/自有技能
vendors/<owner>__<repo>/<category>/<skill>/   同步来的上游技能（必须带 UPSTREAM.json）
index.json                             完整索引（脚本生成，禁止手改）
index.slim.json                        轻量检索索引（脚本生成，禁止手改）
```

硬约束（CI 会拦）：

1. 目录名 = frontmatter `name`，小写 kebab-case，≤64 字符。
2. `description` 必填、单行、≤60 字符写清“做什么”，不要写口号。
3. `metadata.hermes.tags` 至少 3 个，含真实检索词（用户会怎么搜）。
4. 正文里引用 `references/<文件名>.md` 必须真实存在（仓库级 `scripts/…` 走仓库根解析）。
5. 单个技能 ≤200 文件、≤5MB，单文件 ≤1MB。
6. 任何文件里不能出现真实密钥（CI 用正则拦 AWS/GitHub/OpenAI/Slack/私钥/Telegram）。

## Workflow

1. 脚手架：`python3 scripts/new_skill.py --category <cat> --name <name> --description "..."`
2. 写正文，按下面「正文骨架」三节写完再补例子。
3. 本地校验：`python3 scripts/validate.py`（warning 也要看）。
4. 重建索引：`python3 scripts/build_index.py`
5. 提交：`git add -A && git commit -m "skill(<name>): <one line>" && git push`

## 正文骨架

- **When to Use** — 可判别的触发条件 + 明确的 NOT for。
- **Workflow** — 编号步骤，每步是一个能执行的动作，不是“理解用户需求”这种废话。
- **Pitfalls** — 坑 + 原因 + 绕法。这一节决定技能的含金量。
- **Verification** — 怎么证明做对了（命令、断言、输出特征）。

## Pitfalls

- description 写成「A comprehensive guide to…」→ 检索命中率崩，且 CI 会因超长报 warning。
- 把整个 API 文档抄进正文 → 正文膨胀、每次加载烧 token；应放 `references/` 并按需引用。
- 只写 happy path → 智能体一遇到报错就失效；报错分支才是技能的价值。
- 手改 index.json → 下次 CI 直接判定索引过期。

## Verification

```bash
python3 scripts/validate.py --strict && python3 scripts/build_index.py --check
```

输出 `0 error / 0 warning` 且「索引最新」才算完。

## References

- 发布前逐项过一遍：`references/authoring-checklist.md`
