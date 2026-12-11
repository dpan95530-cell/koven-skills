#!/usr/bin/env bash
# 一键维护 koven-skills：同步上游 → 同步插件目录 → 校验 → 重建索引 → 导出自检 → 提交。
#
#   bash scripts/maintain.sh              # 全流程，有变化就提交并推送
#   bash scripts/maintain.sh --no-push    # 只在本地提交，不推送
#   bash scripts/maintain.sh --dry-run    # 只跑校验，不改任何东西
#
# 任何一步失败都不会留下半成品：脚本在临时分支上操作，失败即回滚到 main。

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

echo "[maintain] 1/5 同步上游技能"
python3 scripts/sync_upstream.py

echo "[maintain] 2/5 同步插件目录（official+verified+portable community）"
python3 scripts/sync_plugin_catalog.py --tier official --tier verified --tier community --portable-only

echo "[maintain] 3/5 校验"
python3 scripts/validate.py --strict

echo "[maintain] 4/5 重建索引 + 导出自检"
python3 scripts/build_index.py
python3 scripts/export.py --client all --check

echo "[maintain] 5/5 提交"
git add -A
if git diff --cached --quiet; then
  echo "[maintain] 无变化，什么都没提交。"
  git checkout "$BASE_BRANCH" >/dev/null 2>&1
  git branch -D "$BRANCH" >/dev/null 2>&1 || true
  exit 0
fi

SUMMARY="$(git diff --cached --stat | tail -1)"
COUNTS="$(python3 -c 'import json;d=json.load(open("index.json"));print("/".join(str(d["counts"][k]) for k in ("skills","plugins","catalog_plugins")))')"
git -c user.name="koven-skill-bot" -c user.email="bot@users.noreply.github.com" \
    commit -q -m "chore(auto): 维护同步 $(date -u +%Y-%m-%d) — skills/plugins/catalog=${COUNTS}" \
                     -m "$SUMMARY"

git checkout "$BASE_BRANCH" >/dev/null 2>&1
git merge --ff-only "$BRANCH" >/dev/null
if [ "$NO_PUSH" = "0" ]; then
  git push origin "$BASE_BRANCH"
  echo "[maintain] 已推送 $(git rev-parse --short HEAD) — counts=${COUNTS}"
else
  echo "[maintain] 已本地提交（未推送） $(git rev-parse --short HEAD)"
fi
trap - ERR
