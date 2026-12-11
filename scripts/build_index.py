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

SKILL_SLIM = ("kind", "name", "description", "description_zh", "uid", "identifier", "category",
              "subcategory", "tags", "tags_zh", "path", "source", "trust_level", "license", "bytes",
              "security", "translation")
PLUGIN_SLIM = ("kind", "name", "description", "description_zh", "identifier", "path", "skills",
               "connectors", "trust_level", "license", "bytes", "category", "subcategory", "tags_zh",
               "security")
CONNECTOR_SLIM = ("kind", "name", "description", "identifier", "slug", "category", "transport",
                  "url", "command", "auth", "tags")
CATALOG_SLIM = ("kind", "name", "description", "description_zh", "identifier", "category",
                "subcategory", "kind_detail", "tier", "trust_level", "manifest", "manifest_path",
                "portable", "contents", "tags_zh", "install", "security", "translation",
                "featured", "featured_why", "capability", "capability_why",
                "provides", "env", "requires_hermes")
_LIST_FIELDS = {"tags", "tags_zh", "skills", "connectors", "contents"}


def load_featured(root: Path) -> dict:
    """精选清单 → {name: why}。只影响排序与 featured 标记，不改内容。"""
    path = root / "catalog" / "featured.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for rank, item in enumerate(data.get("items", [])):
        if item.get("name"):
            out[item["name"]] = (rank, item.get("why", ""))
    return out


def load_security(root: Path) -> dict:
    """security/report.json → {uid: {verdict, findings}}，用于给每个条目打风险标签。"""
    path = root / "security" / "report.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data.get("items") or {}


def _apply_security(entries: list[dict], report: dict, key_of) -> None:
    for entry in entries:
        item = report.get(key_of(entry)) or {}
        verdict = item.get("verdict") or "unknown"
        findings = item.get("findings") or []
        entry["security"] = {"verdict": verdict, "findings": len(findings),
                             "rules": sorted({f.get("rule", "") for f in findings if f.get("rule")})}


def load_i18n(root: Path) -> dict:
    path = root / "i18n" / "zh.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data.get("entries") or {}


def _apply_i18n(entries: list[dict], translations: dict, key_of) -> None:
    for entry in entries:
        tr = translations.get(key_of(entry)) or {}
        entry["description_zh"] = tr.get("description_zh", "")
        entry["tags_zh"] = tr.get("tags_zh", [])
        entry["translation"] = {"provider": tr.get("provider", ""),
                                "reviewed": bool(tr.get("reviewed"))} if tr else {}


def _provides(item: dict) -> dict:
    """插件声明式能力清单：市场卡片上「技能 / MCP / 工具 N / 钩子 N」这几个标签的数据源。"""
    caps = item.get("capabilities") or {}
    contents = item.get("contents") or []
    return {
        "skills": "skills" in contents or bool(caps.get("skills")),
        "commands": len(caps.get("commands") or []),
        "agents": len(caps.get("agents") or []),
        "mcp": "mcp" in contents,
        "tools": len(caps.get("tools") or []),
        "hooks": len(caps.get("hooks") or []),
    }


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
            "subcategory": item.get("kind", ""),
            "kind_detail": item.get("kind", ""),
            "tier": item.get("tier", "community"),
            "path": "",
            "version": item.get("version", ""),
            "docs": item.get("docs_url", ""),
            "capabilities": item.get("capabilities", {}),
            "manifest": item.get("manifest", ""),
            "manifest_path": item.get("manifest_path", ""),
            "portable": bool(item.get("portable")),
            "capability": item.get("capability", ""),
            "capability_why": item.get("capability_why", ""),
            "provides": _provides(item),
            "env": list((item.get("capabilities") or {}).get("requires_env") or []),
            "requires_hermes": item.get("requires_hermes", ""),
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
    featured = load_featured(root)
    for entry in catalog:
        rank_why = featured.get(entry.get("name", ""))
        entry["featured"] = bool(rank_why)
        entry["featured_why"] = (rank_why or (0, ""))[1]
    # 精选按人工排序（featured.json 的顺序就是推荐顺序），其余按领域
    catalog.sort(key=lambda e: (0, featured.get(e.get("name", ""), (999, ""))[0], "")
                 if e.get("featured") else (1, 0, e.get("category", "") + e.get("name", "")))
    security = load_security(root)
    _apply_security(skills, security, lambda e: e.get("uid", ""))
    _apply_security(plugins, security, lambda e: f"plugin:{e.get('name', '')}")
    _apply_security(catalog, security, lambda e: f"catalog:{e.get('name', '')}")
    # 被隔离的条目不进索引（等于不可安装），但要留下记录
    for bucket in (skills, catalog):
        kept = []
        for entry in bucket:
            if (entry.get("security") or {}).get("verdict") == "quarantined":
                problems.append(f"quarantined: {entry.get('uid') or entry.get('identifier')}")
                continue
            kept.append(entry)
        bucket[:] = kept
    translations = load_i18n(root)
    _apply_i18n(skills, translations, lambda e: e.get("uid", ""))
    _apply_i18n(plugins, translations, lambda e: f"plugin:{e.get('name', '')}")
    _apply_i18n(catalog, translations, lambda e: f"catalog:{e.get('name', '')}")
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


def _first_diff(current: dict, expected: dict) -> str:
    """给 CI 日志用：指出第一个不一致的位置，别让人猜。"""
    for key in ("counts", "skills", "plugins", "connectors", "catalog_plugins", "schema_version"):
        if key not in current or key not in expected:
            return f"{key} 缺失"
        a, b = current[key], expected[key]
        if a == b:
            continue
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                return f"{key} 长度 {len(a)} vs {len(b)}"
            for i, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    name = x.get("uid") or x.get("name") or x.get("identifier") or i
                    fields = [f for f in set(x) | set(y) if x.get(f) != y.get(f)]
                    return f"{key}[{name}] 字段 {sorted(fields)[:6]}"
        return f"{key} 值不同"
    return "无差异（可能是顺序问题）"


def _strip_volatile(index: dict) -> dict:
    clone = json.loads(json.dumps(index, ensure_ascii=False))
    clone.pop("generated_at", None)
    clone.pop("commit", None)
    return clone


def _unchanged(path: Path, data: dict) -> bool:
    """判断是否需要重写文件：只忽略 generated_at。

    `commit` 必须参与比较——两段式提交里唯一的变化就是它（内容提交没变、索引要指过去）。
    """
    if not path.is_file():
        return False
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    left = {k: v for k, v in old.items() if k != "generated_at"}
    right = {k: v for k, v in data.items() if k != "generated_at"}
    return left == right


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
                detail = _first_diff(current, expected)
                stale.append(f"{path.name} 与仓库内容不一致 ({detail})")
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

    # 领域 → 子领域分布：engineering 不再是一个黑洞
    breakdown: dict[str, dict[str, int]] = {}
    for bucket in ("skills", "plugins", "catalog_plugins"):
        for entry in built["full"][bucket]:
            cat = entry.get("category") or "other"
            sub = entry.get("subcategory") or "other"
            breakdown.setdefault(cat, {})
            breakdown[cat][sub] = breakdown[cat].get(sub, 0) + 1
    total = sum(sum(v.values()) for v in breakdown.values()) or 1
    print("领域分布（含子领域，前 6）：")
    for cat, subs in sorted(breakdown.items(), key=lambda kv: -sum(kv[1].values()))[:6]:
        top = ", ".join(f"{k}={v}" for k, v in sorted(subs.items(), key=lambda kv: -kv[1])[:5])
        share = 100 * sum(subs.values()) / total
        print(f"  {cat:<14} {sum(subs.values()):>4} ({share:4.1f}%)  {top}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
