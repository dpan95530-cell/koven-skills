"""生成技能索引：index.json（完整）与 index.slim.json（轻量检索）。

供智能体应用直接拉取的静态清单，字段与 Hermes 的 skills-index.json 对齐。

用法：
    python3 scripts/build_index.py                 # 写入 index.json / index.slim.json
    python3 scripts/build_index.py --check         # CI 用：索引过期则退出码 1
    python3 scripts/build_index.py --print-stats   # 只打统计
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import load_skill, walk_skills  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INDEX_VERSION = 1
SLIM_FIELDS = ("name", "description", "identifier", "category", "tags", "path", "source", "trust_level")


def _git_commit() -> str:
    for env_key in ("GITHUB_SHA", "GIT_COMMIT"):
        if os.environ.get(env_key):
            return os.environ[env_key][:12]
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except Exception:
        return ""


def _generated_at() -> str:
    # SOURCE_DATE_EPOCH 让构建可复现（CI 里用于「索引是否最新」判定）
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch and epoch.isdigit():
        ts = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
    else:
        ts = datetime.now(tz=timezone.utc)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def collect(root: Path = ROOT) -> tuple[list[dict], list[str]]:
    entries, problems = [], []
    for skill_dir, rel in walk_skills(root):
        try:
            skill = load_skill(root, skill_dir, rel)
        except Exception as exc:  # 单个技能损坏不应让整个索引构建失败
            problems.append(f"{rel}: {exc}")
            continue
        entries.append(skill.to_index_entry())
    entries.sort(key=lambda e: e["identifier"])
    return entries, problems


def build(root: Path = ROOT, *, stamp: bool = True) -> dict:
    entries, problems = collect(root)
    commit = _git_commit()
    index = {
        "schema_version": INDEX_VERSION,
        "generated_at": _generated_at() if stamp else "",
        "commit": commit,
        "skill_count": len(entries),
        "skills": entries,
    }
    slim = {
        "schema_version": INDEX_VERSION,
        "generated_at": index["generated_at"],
        "commit": index["commit"],
        "skill_count": len(entries),
        "skills": [{k: e.get(k, "" if k != "tags" else []) for k in SLIM_FIELDS} for e in entries],
    }
    return {"full": index, "slim": slim, "problems": problems}


def _dump(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=False) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="索引过期则失败（不写文件）")
    ap.add_argument("--print-stats", action="store_true")
    ap.add_argument("--no-stamp", action="store_true", help="不写时间戳/commit（可复现构建）")
    args = ap.parse_args()

    built = build(stamp=not args.no_stamp)
    for problem in built["problems"]:
        print(f"[warn] 跳过损坏技能：{problem}", file=sys.stderr)

    full_path, slim_path = ROOT / "index.json", ROOT / "index.slim.json"

    if args.check:
        stale = []
        for path, key in ((full_path, "full"), (slim_path, "slim")):
            if not path.is_file():
                stale.append(f"{path.name} 不存在")
                continue
            current = json.loads(path.read_text(encoding="utf-8"))
            expected = json.loads(json.dumps(built[key], ensure_ascii=False))
            current.pop("generated_at", None)
            expected.pop("generated_at", None)
            current.pop("commit", None)
            expected.pop("commit", None)
            if current != expected:
                stale.append(f"{path.name} 与技能目录不一致")
        if stale:
            for item in stale:
                print(f"[stale] {item}", file=sys.stderr)
            print("请运行 python3 scripts/build_index.py 后提交。", file=sys.stderr)
            return 1
        print(f"索引最新（{built['full']['skill_count']} 个技能）。")
        return 0

    _dump(full_path, built["full"])
    _dump(slim_path, built["slim"])
    count = built["full"]["skill_count"]
    print(f"已写入 {full_path.name} / {slim_path.name}：{count} 个技能")
    if not built["full"]["commit"]:
        print("[note] commit 为空（构建时还没有 HEAD）。锁版本请用 git tag，见 docs/CONSUMING.md", file=sys.stderr)
    if args.print_stats or True:
        by_source: dict[str, int] = {}
        for entry in built["full"]["skills"]:
            by_source[entry["source"]] = by_source.get(entry["source"], 0) + 1
        for source, n in sorted(by_source.items(), key=lambda kv: -kv[1]):
            print(f"  {source:<28} {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
