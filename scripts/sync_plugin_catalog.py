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

from skillfmt import normalise_catalog_domain, parse_yaml  # noqa: E402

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


def _http_ok(url: str, timeout: float = 15) -> bool:
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "koven-skills-catalog"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status == 200
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False          # 真没有，不必重试
        except Exception:
            pass
        time.sleep(0.5 * (attempt + 1))   # 瞬时失败重试一次，避免把 portable 误判成 legacy
    return False


def probe_manifest(entry: dict) -> str:
    """在 pinned sha 上看这个插件到底是可移植的 Agent Plugins，还是 Hermes 专有形态。

    - `plugin.json`  → agent-plugins（别的客户端也能装）
    - `plugin.yaml`  → hermes-legacy（Python 插件，只有 Hermes 能跑）
    """
    repo_path = entry["repo"].split("github.com/")[-1].strip("/")
    prefix = f"{entry['subdir'].strip('/')}/" if entry.get("subdir") else ""
    base = f"https://raw.githubusercontent.com/{repo_path}/{entry['sha']}/{prefix}"
    if _http_ok(f"{base}plugin.json"):
        return "agent-plugins"
    if _http_ok(f"{base}plugin.yaml"):
        return "hermes-legacy"
    return "unknown"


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
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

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
            entries.append(entry)

        entries.sort(key=lambda e: (e["category"], e["name"]))
        if not args.no_probe and entries:
            with ThreadPoolExecutor(max_workers=12) as pool:
                manifests = list(pool.map(probe_manifest, entries))
            for entry, manifest in zip(entries, manifests):
                entry["manifest"] = manifest
                entry["portable"] = manifest == "agent-plugins"
            if args.portable_only:
                before = len(entries)
                entries = [e for e in entries if e["portable"] or e["tier"] in ("official", "verified")]
                print(f"portable-only：{before} → {len(entries)} 个（官方/认证档全保留）")
            portable = sum(1 for e in entries if e["portable"])
            print(f"形态：{portable} 个 agent-plugins（跨客户端可装）/ "
                  f"{len(entries) - portable} 个 hermes-legacy（仅 Hermes）")
        payload = {
            "schema_version": 1,
            "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": {"repo": args.repo, "path": args.path, "commit": sha},
            "tiers": tiers,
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
