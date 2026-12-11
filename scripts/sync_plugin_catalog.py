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
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import parse_yaml  # noqa: E402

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
        "category": str(entry.get("category") or "general").strip('"'),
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
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已写入 {OUT.relative_to(ROOT)}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
