#!/usr/bin/env bash
# 一键维护 koven-skills：同步上游 → 同步插件目录 → 校验 → 提交内容 → 用内容 sha 生成索引 → 提交索引 → 推送 + 打 tag。
#
#   bash scripts/maintain.sh              # 全流程，有变化就提交、推送、打 tag
#   bash scripts/maintain.sh --no-push    # 只在本地提交 + 打本地 tag
#   bash scripts/maintain.sh --dry-run    # 只跑校验，不改任何东西
#
# 设计要点：
#   * 两段式提交：先提交内容，再用该 commit 的完整 40 位 sha 生成索引 —— index.json 的 commit
#     因此精确指向「包含全部技能文件」的那棵树，不会出现「索引在其后的提交里、路径却 404」。
#   * 任何一步失败都回滚到原分支，不留半成品。
#   * 每次真实变更都打 tag（vYYYY.MM.DD-N），tag 是对外唯一认可的稳定引用。

set -euo pipefail
cd "$(dirname "$0")/.."

BRANCH="maintenance/auto"
NO_PUSH=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --no-push) NO_PUSH=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

git rev-parse --is-inside-work-tree >/dev/null
REPO_SLUG="$(git remote get-url origin | sed -E 's#^(git@github.com:|https://github.com/)##; s#[.]git$##')"

if [ "$DRY_RUN" = "1" ]; then
  python3 scripts/validate.py --strict
  python3 scripts/build_index.py --check
  python3 scripts/export.py --client all --check
  exit 0
fi

BASE_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
git checkout -B "$BRANCH"

rollback() {
  echo "[maintain] 失败，回滚到 ${BASE_BRANCH}" >&2
  git reset --hard >/dev/null 2>&1 || true
  git clean -fd vendors skills plugins catalog >/dev/null 2>&1 || true
  git checkout "$BASE_BRANCH" >/dev/null 2>&1 || true
}
trap rollback ERR

echo "[maintain] 1/8 同步上游技能"
python3 scripts/sync_upstream.py

echo "[maintain] 2/8 同步插件目录（official + verified + portable community）"
python3 scripts/sync_plugin_catalog.py --tier official --tier verified --tier community --portable-only

echo "[maintain] 3/8 补中文字段（description_zh / tags_zh）"
python3 scripts/i18n.py --update
python3 scripts/i18n.py --apply-manual
python3 scripts/i18n.py --retranslate-tags
python3 scripts/i18n.py --sync-catalog

echo "[maintain] 4/8 安全审查（block 级隔离，自有技能命中即失败）"
python3 scripts/guard.py

echo "[maintain] 5/8 校验"
python3 scripts/validate.py --strict

echo "[maintain] 6/8 提交内容（不含索引）"
git add -A -- . ':(exclude)index.json' ':(exclude)index.slim.json'
CONTENT_CHANGED=0
if ! git diff --cached --quiet; then
  CONTENT_CHANGED=1
  SUMMARY="$(git diff --cached --stat | tail -1)"
  git -c user.name="koven-skill-bot" -c user.email="bot@users.noreply.github.com" \
      commit -q -m "chore(auto): 内容同步 $(date -u +%Y-%m-%d)" -m "$SUMMARY"
fi
CONTENT_SHA="$(git rev-parse HEAD)"

echo "[maintain] 7/8 用内容 sha 生成索引：${CONTENT_SHA:0:12}"
KOVEN_SOURCE_COMMIT="$CONTENT_SHA" python3 scripts/build_index.py
python3 scripts/export.py --client all --check

INDEX_CHANGED=0
git add index.json index.slim.json
if ! git diff --cached --quiet; then
  INDEX_CHANGED=1
  git -c user.name="koven-skill-bot" -c user.email="bot@users.noreply.github.com" \
      commit -q -m "chore(index): 重建索引 @ ${CONTENT_SHA:0:12}" \
               -m "index.commit 指向内容提交 ${CONTENT_SHA}"
fi

COUNTS="$(python3 -c 'import json;d=json.load(open("index.json"));print("/".join(str(d["counts"][k]) for k in ("skills","plugins","catalog_plugins")))')"

echo "[maintain] 8/8 合并 / 推送 / 打 tag"
git checkout "$BASE_BRANCH" >/dev/null 2>&1
git merge --ff-only "$BRANCH" >/dev/null
git branch -d "$BRANCH" >/dev/null 2>&1 || true

if [ "$CONTENT_CHANGED" = "0" ] && [ "$INDEX_CHANGED" = "0" ]; then
  echo "[maintain] 无变化，未提交、未打 tag。counts=${COUNTS}"
  trap - ERR
  exit 0
fi

if [ "$NO_PUSH" = "0" ]; then
  git push origin "$BASE_BRANCH"
  # 打 tag 前从 API 读回远端索引（raw.githubusercontent 会被 CDN 缓存，不可信）
  REMOTE_COUNTS="$(gh api "repos/${REPO_SLUG}/contents/index.slim.json?ref=$(git rev-parse HEAD)" -q .content | base64 -d | python3 -c 'import json,sys;d=json.load(sys.stdin);print("/".join(str(d["counts"][k]) for k in ("skills","plugins","catalog_plugins")))')"
  if [ "$REMOTE_COUNTS" != "$COUNTS" ]; then
    echo "[maintain] 远端索引 counts=${REMOTE_COUNTS} != 本地 ${COUNTS}，拒绝打 tag" >&2
    exit 1
  fi
fi

TODAY="$(date -u +%Y.%m.%d)"
# 取当天最大序号 +1（不能用 wc -l：删过 tag 后会重名，git tag 报 already exists）
N=1
while git rev-parse -q --verify "refs/tags/v${TODAY}-${N}" >/dev/null \
   || git ls-remote --exit-code --tags origin "refs/tags/v${TODAY}-${N}" >/dev/null 2>&1; do
  N=$((N + 1))
done
TAG="v${TODAY}-${N}"
# tag 必须指向索引提交（HEAD）；index.commit 字段才指向内容提交
git tag -a "$TAG" -m "skills snapshot ${TODAY}: ${COUNTS}" "$BASE_BRANCH"
if [ "$NO_PUSH" = "0" ]; then
  git push origin "$TAG"
fi
echo "[maintain] 完成：HEAD=$(git rev-parse --short HEAD) content=${CONTENT_SHA:0:12} tag=${TAG} counts=${COUNTS}"
trap - ERR
