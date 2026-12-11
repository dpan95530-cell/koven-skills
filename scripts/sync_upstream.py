"""从上游仓库聚合技能到 vendors/（可重复执行、按 commit 固定、保留溯源）。

设计要点：
  * 只读 GitHub API 拿 tree（1~2 次调用/仓库），文件走 raw.githubusercontent 的 pinned commit
    —— 不消耗 API 配额，且同样的 commit 一定拿到同样的字节。
  * 每个技能写一份 UPSTREAM.json（repo/path/commit/license/origin_sha256），
    下游据此做更新检测与去重。
  * 默认不覆盖已存在且 commit 未变的技能（--force 强制重拉）。

用法：
    python3 scripts/sync_upstream.py                 # 同步 sources.json 中 enabled 的源
    python3 scripts/sync_upstream.py --only anthropic-skills
    python3 scripts/sync_upstream.py --dry-run
    python3 scripts/sync_upstream.py --force
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import normalise_domain  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "sources.json"
SKIP_BLOBS = (".github/", "node_modules/", "__pycache__/", ".git/", "dist/", "build/", ".next/",
              "coverage/", ".venv/", "venv/", "target/", "vendor/bundle/")
MAX_FILE_BYTES = 5_000_000
MAX_SKILL_BYTES = 20_000_000
MAX_FILES = 300


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    try:
        return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return ""


class Gh:
    def __init__(self) -> None:
        self.token = _token()

    def _headers(self) -> dict:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "koven-skills-sync"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def get_json(self, url: str) -> dict | None:
        req = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            print(f"  ! API {exc.code} {url}", file=sys.stderr)
            return None
        except Exception as exc:
            print(f"  ! {exc} {url}", file=sys.stderr)
            return None

    def get_raw(self, repo: str, commit: str, path: str) -> bytes | None:
        url = f"https://raw.githubusercontent.com/{repo}/{commit}/{path}"
        req = urllib.request.Request(url, headers={"User-Agent": "koven-skills-sync"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except Exception as exc:
            print(f"  ! raw {exc} {path}", file=sys.stderr)
            return None


def _included(name: str, cfg: dict) -> bool:
    include = cfg.get("include") or ["*"]
    exclude = cfg.get("exclude") or []
    if not any(fnmatch.fnmatch(name, pat) for pat in include):
        return False
    return not any(fnmatch.fnmatch(name, pat) for pat in exclude)


def sync_source(gh: Gh, cfg: dict, *, force: bool, dry_run: bool) -> dict:
    slug = cfg["slug"]
    repo = cfg["repo"]
    prefix = (cfg.get("path") or "").strip("/")
    owner_repo_dir = repo.replace("/", "__", 1)
    vendor_root = ROOT / "vendors" / owner_repo_dir

    print(f"→ {slug} ({repo}/{prefix})")
    info = gh.get_json(f"https://api.github.com/repos/{repo}")
    if not info:
        return {"slug": slug, "status": "repo_unreachable", "skills": 0}
    commit = cfg.get("ref") or info.get("default_branch") or "main"

    # 用 commit sha 固定内容（branch 会移动，sha 不会）
    ref_json = gh.get_json(f"https://api.github.com/repos/{repo}/commits/{commit}")
    commit_sha = (ref_json or {}).get("sha") or commit

    tree_json = gh.get_json(
        f"https://api.github.com/repos/{repo}/git/trees/{commit_sha}?recursive=1")
    if not tree_json or "tree" not in tree_json:
        return {"slug": slug, "status": "tree_failed", "skills": 0}
    tree = tree_json["tree"]

    blobs = [e for e in tree if e.get("type") == "blob" and not e["path"].startswith(SKIP_BLOBS)]
    if prefix:
        blobs = [e for e in blobs if e["path"].startswith(prefix + "/")]

    skill_mds = [e["path"] for e in blobs if e["path"].endswith("/SKILL.md") or e["path"] == "SKILL.md"]
    written = skipped = failed = 0
    report = []

    for skill_md in skill_mds:
        skill_dir = skill_md[: -len("/SKILL.md")] if "/" in skill_md else ""
        skill_name = PurePosixPath(skill_dir).name if skill_dir else repo.split("/")[-1]
        if not _included(skill_name, cfg):
            skipped += 1
            continue
        # 领域：category_map 覆盖 > 上游目录名（归一）> 来源默认
        subdir = PurePosixPath(skill_dir).parent.name if skill_dir and "/" in skill_dir else ""
        domain = ((cfg.get("category_map") or {}).get(skill_name)
                  or normalise_domain(subdir or cfg.get("category") or "other"))
        target = vendor_root / domain / skill_name
        upstream_file = target / "UPSTREAM.json"
        if upstream_file.is_file() and not force and not dry_run:
            try:
                current = json.loads(upstream_file.read_text(encoding="utf-8"))
            except Exception:
                current = {}
            if current.get("commit") == commit_sha and current.get("path") == skill_dir:
                skipped += 1
                continue

        members = [
            e for e in blobs
            if (e["path"].startswith(skill_dir + "/") if skill_dir else "/" not in e["path"])
        ]
        oversized = [e["path"] for e in members if e.get("size", 0) > MAX_FILE_BYTES]
        if oversized:
            failed += 1
            report.append({"skill": skill_name, "status": "file_too_large", "files": oversized[:3]})
            continue
        if len(members) > MAX_FILES or sum(e.get("size", 0) for e in members) > MAX_SKILL_BYTES:
            failed += 1
            report.append({"skill": skill_name, "status": "too_large", "files": len(members)})
            continue
        if dry_run:
            written += 1
            report.append({"skill": skill_name, "status": "would_write", "files": len(members)})
            continue

        # 先全部下载到内存，任何一个失败就整条丢弃——绝不留半拷贝的技能
        contents: dict[str, bytes] = {}
        ok = True
        for entry in members:
            rel = entry["path"][len(skill_dir) + 1:] if skill_dir else entry["path"]
            data = gh.get_raw(repo, commit_sha, entry["path"]) or gh.get_raw(repo, commit_sha, entry["path"])
            if data is None:
                ok = False
                break
            contents[rel] = data

        if not ok:
            shutil.rmtree(target, ignore_errors=True)
            failed += 1
            report.append({"skill": skill_name, "status": "download_failed"})
            continue

        for rel, data in contents.items():
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        manifest = {
            "repo": repo,
            "slug": slug,
            "path": skill_dir,
            "domain": domain,
            "upstream_dir": subdir,
            "commit": commit_sha,
            "license": cfg.get("license", ""),
            "trust_level": cfg.get("trust_level", "community"),
            "origin_sha256": hashlib.sha256(
                "".join(sorted(e["path"] + str(e.get("sha", "")) for e in members)).encode()
            ).hexdigest(),
        }
        upstream_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        written += 1
        report.append({"skill": skill_name, "status": "written", "files": len(members)})

    print(f"   {written} 写入 / {skipped} 跳过 / {failed} 失败")
    return {"slug": slug, "repo": repo, "commit": commit_sha, "status": "ok",
            "skills": written, "skipped": skipped, "failed": failed, "detail": report}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", default=[], help="只同步指定 slug")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    config = json.loads(SOURCES.read_text(encoding="utf-8"))
    all_sources = config.get("sources", [])
    # --only 可显式指定未启用（enabled:false）的来源，用于试跑
    sources = [s for s in all_sources if s["slug"] in args.only] if args.only else [
        s for s in all_sources if s.get("enabled", True)]
    if not sources:
        print("没有匹配的来源。", file=sys.stderr)
        return 1

    gh = Gh()
    if not gh.token:
        print("[warn] 未检测到 GITHUB_TOKEN / gh 登录，GitHub API 会限流（60 次/小时）", file=sys.stderr)

    results = [sync_source(gh, cfg, force=args.force, dry_run=args.dry_run) for cfg in sources]
    total = sum(r.get("skills", 0) for r in results)
    print(json.dumps({"sources": results, "total_written": total}, ensure_ascii=False, indent=1))
    return 0 if all(r.get("status") in ("ok", "repo_unreachable", "tree_failed") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
