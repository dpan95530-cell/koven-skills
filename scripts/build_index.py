"""生成清单：index.json（完整）与 index.slim.json（轻量检索）。

一次索引覆盖三类资产：
  * skills      —— Agent Skills 标准的 SKILL.md
  * plugins     —— Agent Plugins 1.0.0 的 plugin.json（可打包 skills + mcp）
  * connectors  —— MCP 连接器（connector.json 元数据 + mcp.json 服务定义）

用法：
    python3 scripts/build_index.py                 # 写入 index.json / index.slim.json
    python3 scripts/build_index.py --check         # CI：与目录不一致则退出码 1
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

from skillfmt import (  # noqa: E402
    load_connector, load_plugin, load_skill, normalise_catalog_domain,
    walk_connectors, walk_plugins, walk_skills,
)

ROOT = Path(__file__).resolve().parent.parent
INDEX_VERSION = 3

SKILL_SLIM = ("kind", "name", "description", "uid", "identifier", "category", "tags",
              "path", "source", "trust_level", "license", "bytes")
PLUGIN_SLIM = ("kind", "name", "description", "identifier", "path", "skills", "connectors",
               "trust_level", "license", "bytes")
CONNECTOR_SLIM = ("kind", "name", "description", "identifier", "slug", "category", "transport",
                  "url", "command", "auth", "tags")
CATALOG_SLIM = ("kind", "name", "description", "identifier", "category", "kind_detail", "tier",
                "trust_level", "manifest", "manifest_path", "portable", "contents", "install")
_LIST_FIELDS = {"tags", "skills", "connectors"}


def load_catalog(root: Path) -> list[dict]:
    """catalog/plugins.json：外部插件目录（repo + 40 位 sha pin，不镜像代码）。"""
    path = root / "catalog" / "plugins.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    source = data.get("source") or {}
    origin = f"catalog:{str(source.get('repo', '')).split('/')[-1] or 'external'}"
    out = []
    for item in data.get("plugins") or []:
        out.append({
            "kind": "plugin",
            "name": item.get("name", ""),
            "description": item.get("description", ""),
            "identifier": f"{origin}/{item.get('name', '')}",
            "source": origin,
            "trust_level": item.get("trust_level", "community"),
            "category": normalise_catalog_domain(item.get("category", "other")),
            "kind_detail": item.get("kind", ""),
            "tier": item.get("tier", "community"),
            "path": "",
            "version": item.get("version", ""),
            "docs": item.get("docs_url", ""),
            "capabilities": item.get("capabilities", {}),
            "manifest": item.get("manifest", ""),
            "manifest_path": item.get("manifest_path", ""),
            "portable": bool(item.get("portable")),
            "contents": item.get("contents", []),
            "install": {"repo": item.get("repo", ""), "sha": item.get("sha", ""),
                        "subdir": item.get("subdir", "")},
        })
    return out


def _git_commit() -> str:
    """索引所描述的「内容提交」的完整 40 位 sha。

    由 `KOVEN_SOURCE_COMMIT` 显式传入（maintain.sh 的两段式提交：先提交内容，再用该 sha 生成索引），
    否则退回当前 HEAD（此时 HEAD 就是内容提交，因为索引还没提交）。
    """
    explicit = os.environ.get("KOVEN_SOURCE_COMMIT", "").strip()
    if explicit:
        return explicit
    for env_key in ("GITHUB_SHA", "GIT_COMMIT"):
        value = os.environ.get(env_key, "").strip()
        if value:
            return value
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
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


def _slim(entries: list[dict], fields: tuple[str, ...], max_desc: int = 0) -> list[dict]:
    out = []
    for e in entries:
        item = {k: (e.get(k) if e.get(k) is not None else ([] if k in _LIST_FIELDS else ""))
                for k in fields}
        if max_desc and isinstance(item.get("description"), str) and len(item["description"]) > max_desc:
            item["description"] = item["description"][: max_desc - 1].rstrip() + "…"
        out.append(item)
    return out


def collect(root: Path = ROOT) -> dict:
    problems: list[str] = []
    skills, plugins, connectors = [], [], []
    for skill_dir, rel in walk_skills(root):
        try:
            skills.append(load_skill(root, skill_dir, rel).to_index_entry())
        except Exception as exc:  # 单个坏条目不应让整个索引构建失败
            problems.append(f"{rel}: {exc}")
    for plugin_dir, rel in walk_plugins(root):
        try:
            plugins.append(load_plugin(root, plugin_dir, rel))
        except Exception as exc:
            problems.append(f"{rel}: {exc}")
    for conn_dir, rel in walk_connectors(root):
        try:
            connectors.append(load_connector(root, conn_dir, rel))
        except Exception as exc:
            problems.append(f"{rel}: {exc}")
    for bucket in (skills, plugins, connectors):
        bucket.sort(key=lambda e: e["identifier"])
    catalog = load_catalog(root)
    return {"skills": skills, "plugins": plugins, "connectors": connectors,
            "catalog_plugins": catalog, "problems": problems}


def build(root: Path = ROOT, *, stamp: bool = True) -> dict:
    data = collect(root)
    meta = {
        "schema_version": INDEX_VERSION,
        "generated_at": _generated_at() if stamp else "",
        "commit": _git_commit(),
        "counts": {k: len(data[k]) for k in ("skills", "plugins", "connectors", "catalog_plugins")},
        "skill_count": len(data["skills"]),   # 旧消费方兼容字段
    }
    full = dict(meta, **{k: data[k] for k in ("skills", "plugins", "connectors", "catalog_plugins")})
    slim = dict(meta,
                skills=_slim(data["skills"], SKILL_SLIM),
                plugins=_slim(data["plugins"], PLUGIN_SLIM),
                connectors=_slim(data["connectors"], CONNECTOR_SLIM),
                catalog_plugins=_slim(data["catalog_plugins"], CATALOG_SLIM, max_desc=240))
    return {"full": full, "slim": slim, "problems": data["problems"]}


def _dump(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _strip_volatile(index: dict) -> dict:
    clone = json.loads(json.dumps(index, ensure_ascii=False))
    clone.pop("generated_at", None)
    clone.pop("commit", None)
    return clone


def _unchanged(path: Path, data: dict) -> bool:
    """只比实质内容：generated_at / commit 变化不该产生新提交。"""
    if not path.is_file():
        return False
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return _strip_volatile(old) == _strip_volatile(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="索引过期则失败（不写文件）")
    ap.add_argument("--no-stamp", action="store_true", help="不写时间戳/commit（可复现构建）")
    args = ap.parse_args()

    built = build(stamp=not args.no_stamp)
    for problem in built["problems"]:
        print(f"[warn] 跳过损坏条目：{problem}", file=sys.stderr)

    full_path, slim_path = ROOT / "index.json", ROOT / "index.slim.json"

    if args.check:
        stale = []
        for path, key in ((full_path, "full"), (slim_path, "slim")):
            if not path.is_file():
                stale.append(f"{path.name} 不存在")
                continue
            current = _strip_volatile(json.loads(path.read_text(encoding="utf-8")))
            expected = _strip_volatile(built[key])
            if current != expected:
                stale.append(f"{path.name} 与仓库内容不一致")
        if stale:
            for item in stale:
                print(f"[stale] {item}", file=sys.stderr)
            print("请运行 python3 scripts/build_index.py 后提交。", file=sys.stderr)
            return 1
        counts = built["full"]["counts"]
        print(f"索引最新（{counts['skills']} 技能 / {counts['plugins']} 插件 / "
              f"{counts['connectors']} 连接器 / {counts['catalog_plugins']} 目录插件）。")
        return 0

    wrote = []
    for path, payload in ((full_path, built["full"]), (slim_path, built["slim"])):
        if not _unchanged(path, payload):
            _dump(path, payload)
            wrote.append(path.name)
    counts = built["full"]["counts"]
    summary = (f"{counts['skills']} 技能 / {counts['plugins']} 插件 / "
               f"{counts['connectors']} 连接器 / {counts['catalog_plugins']} 目录插件")
    if wrote:
        print(f"已写入 {' / '.join(wrote)}：{summary}")
    else:
        print(f"索引无实质变化，未改写：{summary}")
    if not built["full"]["commit"]:
        print("[note] commit 为空（构建时还没有 HEAD）。锁版本请用 git tag，见 docs/CONSUMING.md", file=sys.stderr)

    by_source: dict[str, int] = {}
    for entry in built["full"]["skills"]:
        by_source[entry["source"]] = by_source.get(entry["source"], 0) + 1
    for source, n in sorted(by_source.items(), key=lambda kv: -kv[1]):
        print(f"  {source:<28} {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
