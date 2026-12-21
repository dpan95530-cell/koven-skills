"""同步 Hermes 官方插件目录（plugin-catalog）为可安装清单。

Hermes 的插件目录是一堆 YAML，每条 = 一个可安装插件 + 精确 40 位 commit pin：
    name / repo / sha / subdir / tier / category / description / capabilities

我们不镜像插件代码（那是各家自己的仓库、各自的 license），只生成**指向性清单**：
catalog/plugins.json 里记录 repo + sha，安装时按 sha 拉，天然可复现。

只收 official / verified 两档（community 有 2900+ 条，噪声太大，按需再开）。

用法：
    python3 scripts/sync_plugin_catalog.py                 # 默认 official+verified
    python3 scripts/sync_plugin_catalog.py --tier official --tier verified --tier community
    python3 scripts/sync_plugin_catalog.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import fine_kind, normalise_catalog_domain, parse_yaml  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "catalog" / "plugins.json"
DEFAULT_REPO = "NousResearch/hermes-agent"
DEFAULT_PATH = "plugin-catalog"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TIER_TRUST = {"official": "trusted", "verified": "trusted", "community": "community"}


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def fetch_catalog(repo: str, path: str, workdir: Path) -> tuple[str, Path]:
    """浅克隆 + sparse checkout，只取目录清单（不拉整仓）。"""
    url = f"https://github.com/{repo}.git"
    subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", url, str(workdir)],
                   capture_output=True, text=True, check=True)
    _git("sparse-checkout", "set", path, cwd=workdir)
    sha = _git("rev-parse", "HEAD", cwd=workdir)
    return sha, workdir / path


def _http_get(url: str, timeout: float = 15, attempts: int = 2) -> bytes | None:
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "koven-skills-catalog"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read() if resp.status == 200 else None
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None          # 真没有，不必重试
        except Exception:
            pass
        time.sleep(0.5 * (attempt + 1))   # 瞬时失败重试，避免把 portable 误判
    return None


# Agent Plugins 包里出现这些扩展键 = 带代码/工具，不是"纯便携包"
NON_PORTABLE_EXTENSION_KEYS = ("tools", "servers", "hooks", "middleware", "dashboard", "desktop")
# 上游只写 general/other 时，用细分类兜底推领域（避免官方插件落到 other）
KIND_TO_DOMAIN = {
    "finance-modeling": "finance", "research": "research", "testing": "testing",
    "agents": "agents", "database": "engineering", "deploy": "engineering", "monitoring": "engineering",
    "devtools": "engineering", "storage": "engineering", "browser": "web",
    "security": "security", "ai-models": "ml", "media": "media", "design": "design",
    "docs": "productivity", "productivity": "productivity", "payments": "payments",
    "analytics": "research", "search": "research", "comms": "communication",
    "marketing": "communication",
}


CLASSIFICATION_PATH = ROOT / "catalog" / "classification.json"
CURATION_PATH = ROOT / "catalog" / "curation.json"
DELISTED_PATH = ROOT / "catalog" / "delisted.json"


def load_curation() -> tuple[dict, dict]:
    """按能力收录的白名单：{name: capability} 与 {capability: why}。"""
    if not CURATION_PATH.is_file():
        return {}, {}
    try:
        data = json.loads(CURATION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}, {}
    keep, why = {}, {}
    for cap, spec in (data.get("capabilities") or {}).items():
        why[cap] = spec.get("why", "")
        for name in spec.get("keep") or []:
            keep[name] = cap
    return keep, why


def apply_curation(entries: list[dict], why: dict) -> tuple[list[dict], list[dict]]:
    """只留白名单里的插件；其余进 delisted（留档，可随时加回）。"""
    keep, why_map = load_curation()
    kept, delisted = [], []
    for entry in entries:
        cap = keep.get(entry.get("name", ""))
        if cap:
            entry["capability"] = cap
            entry["capability_why"] = why_map.get(cap, "")
            kept.append(entry)
        else:
            delisted.append({"name": entry.get("name", ""), "tier": entry.get("tier", ""),
                             "reason": "未进入 curation.json：同类能力已满 3 个，或不属于核心能力"})
    return kept, delisted


def write_delisted(delisted: list[dict]) -> None:
    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": ("按能力收录后未入选的插件。留在本文件里可审计：想加回就把名字写进 "
                 "catalog/curation.json 对应能力的 keep 列表，下次同步自动恢复。"),
        "count": len(delisted),
        "items": sorted(delisted, key=lambda e: (e.get("tier", ""), e.get("name", ""))),
    }
    DELISTED_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")



def load_previous() -> dict[str, dict]:
    """上一轮 catalog/plugins.json（按 name 索引）：探测抖动时用它兜住结论，别让插件凭空消失。"""
    if not OUT.is_file():
        return {}
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {p.get("name"): p for p in old.get("plugins", []) if p.get("name")}

def load_classification() -> dict:
    """插件的人工领域判定表。插件描述是营销文案，关键词匹配会把
    'the real design of any website' 判成 UI 设计——所以领域只认这张表。"""
    if not CLASSIFICATION_PATH.is_file():
        return {}
    try:
        data = json.loads(CLASSIFICATION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in (data.get("items") or {}).items() if isinstance(v, list) and len(v) == 2}


def assign_taxonomy(entry: dict, curated: dict | None = None) -> bool:
    """就地写入 kind / subcategory / category。返回是否命中人工判定表。"""
    curated = curated if curated is not None else load_classification()
    hit = curated.get(entry.get("name", ""))
    if hit:
        entry["category"], entry["subcategory"] = hit[0], hit[1]
        entry["kind"] = hit[1]
        entry["classification"] = "curated"
        return True
    entry["classification"] = "keyword"
    return False


def _legacy_assign_taxonomy(entry: dict) -> None:
    """就地写入 kind / subcategory（细分类），并在上游只给 general/other 时用 kind 推领域。"""
    entry["kind"] = fine_kind(entry)
    entry["subcategory"] = entry["kind"]
    raw = str(entry.get("upstream_category") or "").strip().lower()
    if raw in ("", "general", "other"):
        domain = KIND_TO_DOMAIN.get(entry["kind"], "other")
        if domain != "other":
            entry["category"] = domain


def probe_manifest(entry: dict, *, deep: bool = False) -> dict:
    """在 pinned sha 上探测插件形态，给出可判定的安装闸门字段。

    portable=true 的严格定义（Koven 侧按它决定"可安装"）：
      * 清单是 Agent Plugins v1 的 `plugin.json`（$schema 对得上），且没有 legacy `plugin.yaml`
      * 目录里没有 `__init__.py`（有 = 带 Python 代码）
      * plugin.json 的 extensions 里没有 tools/servers/hooks/middleware/dashboard/desktop
      * 目录清单的 capabilities 里 provides_tools/hooks/middleware 全为空
    """
    repo_path = entry["repo"].split("github.com/")[-1].strip("/")
    prefix = f"{entry['subdir'].strip('/')}/" if entry.get("subdir") else ""
    base = f"https://raw.githubusercontent.com/{repo_path}/{entry['sha']}/{prefix}"

    result = {"manifest": "unknown", "manifest_path": "", "portable": False,
              "portable_reason": "", "contents": []}

    def get(url: str):
        return _http_get(url, timeout=25, attempts=3) if deep else _http_get(url)

    plugin_json = get(f"{base}plugin.json")
    if plugin_json is not None:
        result["manifest"] = "agent-plugins"
        result["manifest_path"] = "plugin.json"
        result["contents"] = ["skills"]
        caps = entry.get("capabilities") or {}
        code_caps = [k for k in ("tools", "hooks", "middleware") if caps.get(k)]
        reasons = []
        if code_caps:
            reasons.append(f"capabilities: {','.join(code_caps)}")
        try:
            manifest = json.loads(plugin_json.decode("utf-8"))
        except Exception:
            manifest = {}
        ext = manifest.get("extensions") if isinstance(manifest.get("extensions"), dict) else {}
        bad_ext = [k for ns in ext.values() if isinstance(ns, dict)
                   for k in ns if k in NON_PORTABLE_EXTENSION_KEYS and ns.get(k)]
        if bad_ext:
            reasons.append(f"extensions: {','.join(sorted(set(bad_ext)))}")
        if get(f"{base}plugin.yaml") is not None:
            reasons.append("plugin.yaml")
        if get(f"{base}__init__.py") is not None:
            reasons.append("__init__.py")
        if get(f"{base}mcp.json") is not None:
            result["contents"].append("mcp")
        result["portable"] = not reasons
        result["portable_reason"] = "; ".join(reasons) or "agent-plugins-v1"
        return result

    if get(f"{base}plugin.yaml") is not None:
        result.update({"manifest": "hermes-legacy", "manifest_path": "plugin.yaml",
                       "portable_reason": "plugin.yaml", "contents": ["native"]})
        return result

    for candidate in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        if get(f"{base}{candidate}") is not None:
            result.update({"manifest": "agent-plugins", "manifest_path": candidate,
                           "portable_reason": "client-specific-manifest", "contents": ["skills"]})
            return result
    return result


def normalise(entry: dict, filename: str) -> dict | None:
    sha = str(entry.get("sha") or "").strip()
    repo = str(entry.get("repo") or "").strip()
    name = str(entry.get("name") or "").strip()
    if not SHA_RE.match(sha) or not repo.startswith("https://") or not name:
        return None
    caps = entry.get("capabilities") if isinstance(entry.get("capabilities"), dict) else {}
    return {
        "name": name,
        "title": str(entry.get("title") or name),
        "repo": repo,
        "sha": sha,
        "subdir": str(entry.get("subdir") or ""),
        "description": " ".join(str(entry.get("description") or "").split()),
        "tier": str(entry.get("tier") or "community").strip('"'),
        "category": normalise_catalog_domain(str(entry.get("category") or "general")),
        "upstream_category": str(entry.get("category") or "").strip('"'),
        "kind": "",
        "version": str(entry.get("version") or ""),
        "requires_hermes": str(entry.get("requires_hermes") or ""),
        "docs_url": str(entry.get("docs_url") or ""),
        "maintainer": str(entry.get("maintainer") or ""),
        "capabilities": {
            "tools": caps.get("provides_tools") or [],
            "hooks": caps.get("provides_hooks") or [],
            "requires_env": caps.get("requires_env") or [],
        },
        "file": filename,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--path", default=DEFAULT_PATH)
    ap.add_argument("--tier", action="append", default=[])
    ap.add_argument("--portable-only", action="store_true",
                    help="只保留可移植的 Agent Plugins（plugin.json）——社区档降噪的主要手段")
    ap.add_argument("--no-probe", action="store_true", help="不探测 plugin.json / plugin.yaml 形态")
    ap.add_argument("--repair-unknown", action="store_true",
                    help="只对现有 catalog/plugins.json 里 manifest=unknown 的条目重新探测（快）")
    ap.add_argument("--reclassify", action="store_true",
                    help="离线重算 kind/category（不发网络请求），用于改了关键词表之后")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.reclassify:
        if not OUT.is_file():
            print("catalog/plugins.json 不存在，先跑一次完整同步。", file=sys.stderr)
            return 1
        payload = json.loads(OUT.read_text(encoding="utf-8"))
        curated = load_classification()
        before = len(payload.get("plugins", []))
        kept, dropped, missing = [], [], []
        for entry in payload.get("plugins", []):
            if not entry.get("portable"):
                dropped.append(entry.get("name"))
                continue
            if not assign_taxonomy(entry, curated):
                missing.append(entry.get("name"))
            kept.append(entry)
        kept, delisted = apply_curation(kept, {})
        payload["plugins"] = kept
        payload["count"] = len(kept)
        payload["excluded_non_portable"] = sorted(dropped)
        write_delisted(delisted)
        print(f"按能力收录：{len(kept)} 个入选，{len(delisted)} 个未入选（见 catalog/delisted.json）")
        if dropped:
            payload["excluded_non_portable"] = sorted(dropped)
            print(f"剔除需要宿主运行时的插件 {len(dropped)} 个（{before} → {len(kept)}）")
        if missing:
            print(f"[warn] {len(missing)} 个插件未在 classification.json 里，落回关键词判定："
                  f"{', '.join(missing[:10])}{' …' if len(missing) > 10 else ''}")
        payload["plugins"].sort(key=lambda e: (e.get("category", ""), e.get("name", "")))
        payload["generated_at"] = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        cats: dict[str, int] = {}
        for e in payload["plugins"]:
            cats[e["category"]] = cats.get(e["category"], 0) + 1
        print("重分类完成：" + ", ".join(f"{k}={v}" for k, v in sorted(cats.items(), key=lambda kv: -kv[1])))
        return 0

    if args.repair_unknown:
        if not OUT.is_file():
            print("catalog/plugins.json 不存在，先跑一次完整同步。", file=sys.stderr)
            return 1
        payload = json.loads(OUT.read_text(encoding="utf-8"))
        targets = [p for p in payload.get("plugins", []) if p.get("manifest") == "unknown" or not p.get("manifest_path")]
        for entry in targets:
            entry.update(probe_manifest(entry, deep=True))
        payload["generated_at"] = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fixed = sum(1 for e in targets if e.get("manifest") != "unknown")
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"修复 {fixed}/{len(targets)} 个 unknown 条目")
        return 0

    tiers = args.tier or ["official", "verified"]
    tmp = Path(tempfile.mkdtemp(prefix="hermes-catalog-"))
    try:
        sha, catalog_dir = fetch_catalog(args.repo, args.path, tmp / "repo")
        entries, skipped = [], {"parse": 0, "tier": 0, "invalid": 0}
        for f in sorted(catalog_dir.glob("*.yaml")):
            if f.name == "removed.yaml":
                continue
            try:
                data = parse_yaml(f.read_text(encoding="utf-8"))
            except Exception:
                skipped["parse"] += 1
                continue
            if not data:
                skipped["parse"] += 1
                continue
            if str(data.get("tier") or "community").strip('"') not in tiers:
                skipped["tier"] += 1
                continue
            entry = normalise(data, f.name)
            if entry is None:
                skipped["invalid"] += 1
                continue
            entry["trust_level"] = TIER_TRUST.get(entry["tier"], "community")
            assign_taxonomy(entry)
            entries.append(entry)

        entries.sort(key=lambda e: (e["category"], e["name"]))
        for entry in entries:
            assign_taxonomy(entry)
        if not args.no_probe and entries:
            with ThreadPoolExecutor(max_workers=12) as pool:
                probes = list(pool.map(probe_manifest, entries))
            for entry, probe in zip(entries, probes):
                entry.update(probe)
            unresolved = [e for e in entries if e["manifest"] == "unknown"]
            if unresolved:
                for entry in unresolved:
                    entry.update(probe_manifest(entry, deep=True))
                still = sum(1 for e in unresolved if e["manifest"] == "unknown")
                print(f"unknown 慢速重试：{len(unresolved)} 个 → 仍未知 {still} 个")
            # 探测失败不等于"不可移植"：raw 偶发限流/超时会把一个合法插件判成 unknown，
            # 直接过滤等于每轮可能静默丢掉条目。上游 repo+sha 没变就沿用上一轮结论。
            prev_plugins = load_previous()
            carried_probe, probe_failed = 0, []
            for entry in entries:
                if entry.get("manifest") != "unknown":
                    continue
                old = prev_plugins.get(entry["name"]) or {}
                same_source = (old.get("repo") == entry["repo"] and old.get("sha") == entry["sha"]
                               and str(old.get("subdir") or "") == str(entry.get("subdir") or ""))
                if same_source and old.get("portable") and old.get("manifest") not in (None, "", "unknown"):
                    for key in ("manifest", "manifest_path", "portable", "portable_reason", "contents"):
                        if key in old:
                            entry[key] = old[key]
                    entry["probe_carried"] = True
                    carried_probe += 1
                else:
                    probe_failed.append(entry)
            if carried_probe:
                print(f"探测失败但上游未变：沿用上一轮 portable 结论 {carried_probe} 个")
            before = len(entries)
            entries = [e for e in entries if e["portable"]]
            print(f"portable-only：{before} → {len(entries)} 个"
                  f"（Koven 只用声明式能力，需要宿主运行时的插件一律不收录）")
            curated_entries, delisted = apply_curation(entries, {})
            # 探测失败且无历史结论的条目留档，而不是无声消失
            for e in probe_failed:
                delisted.append({"name": e.get("name", ""), "tier": e.get("tier", ""),
                                 "reason": "probe_failed：清单探测失败且无上一轮结论可沿用"})
            write_delisted(delisted)
            print(f"按能力收录：{len(curated_entries)} 个入选，{len(delisted)} 个未入选")
            entries = curated_entries
            portable = sum(1 for e in entries if e["portable"])
            print(f"形态：{portable} 个可移植包（portable=true）/ "
                  f"{len(entries) - portable} 个仅原厂运行时（portable=false）")
            reasons: dict[str, int] = {}
            for e in entries:
                if not e["portable"]:
                    key = e.get("portable_reason", "").split(";")[0].split(":")[0] or "unknown"
                    reasons[key] = reasons.get(key, 0) + 1
            if reasons:
                print("不可移植原因：" + ", ".join(f"{k}={v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:6]))
        # 保留上一轮已有的中文（sync 只负责抓上游，不该把译文冲掉）
        previous = load_previous()
        for entry in entries:
            carried = previous.get(entry["name"]) or {}
            for key in ("description_zh", "tags_zh", "translation"):
                if key in carried:
                    entry[key] = carried[key]

        payload = {
            "schema_version": 2,
            "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": {"repo": args.repo, "path": args.path, "commit": sha},
            "tiers": tiers,
            "portable_definition": ("portable=true 当且仅当：plugin.json（Agent Plugins v1）存在且 $schema 合法；"
                                    "无 plugin.yaml、无 __init__.py；plugin.json 的 extensions 不含 "
                                    "tools/servers/hooks/middleware/dashboard/desktop；"
                                    "目录清单 capabilities 的 provides_tools/hooks/middleware 全为空。"
                                    "portable=true 才代表跨客户端可安装。"),
            "kind_definition": ("kind 是领域内的细分类（database/deploy/monitoring/... ），"
                                "由 name+title+description 关键词匹配得出，启发式、可覆盖；"
                                "category 仍然是领域，kind 只用于二级筛选。"),
            "count": len(entries),
            "skipped": skipped,
            "plugins": entries,
        }
        cats: dict[str, int] = {}
        for e in entries:
            cats[e["category"]] = cats.get(e["category"], 0) + 1
        print(f"{len(entries)} 个插件（{', '.join(f'{k}={v}' for k, v in sorted(cats.items()))}）")
        print(f"source commit {sha}，跳过 {skipped}")
        if args.dry_run:
            return 0
        OUT.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
        if OUT.is_file():
            try:
                old = json.loads(OUT.read_text(encoding="utf-8"))
            except Exception:
                old = {}
            compare_old = {k: v for k, v in old.items() if k != "generated_at"}
            compare_new = {k: v for k, v in payload.items() if k != "generated_at"}
            if compare_old == compare_new:
                print("目录无实质变化，未改写 catalog/plugins.json")
                return 0
        OUT.write_text(text, encoding="utf-8")
        print(f"已写入 {OUT.relative_to(ROOT)}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
