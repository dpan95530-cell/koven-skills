"""中文化：给技能与插件补 description_zh / tags_zh（机器翻译 + 人工抽查标记）。

翻译结果落在 `i18n/zh.json`（按 uid 缓存），**不写进上游文件**——vendored 技能每次同步都会被覆盖，
所以译文必须独立存储，由 build_index 合并进索引。源文本变了（src_sha 不匹配）才会重译。

用法：
    python3 scripts/i18n.py --stats              # 覆盖率
    python3 scripts/i18n.py --update             # 翻译缺失/过期的条目
    python3 scripts/i18n.py --update --limit 50  # 分批
    python3 scripts/i18n.py --review anthropic-skills/documents/pdf meta/skill-authoring
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import load_plugin, load_skill, walk_plugins, walk_skills  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "i18n" / "zh.json"
PROVIDER = "google-gtx"
MAX_DESC = 800
SLEEP = 0.12

# 技术词表：机器翻译对术语（frontmatter/index/vendoring…）经常翻错，命中词表优先
TAG_GLOSSARY = {
    "skill": "技能", "skills": "技能", "repo": "仓库", "repository": "仓库",
    "frontmatter": "前置元数据", "index": "索引", "indexing": "索引", "ci": "持续集成",
    "cli": "命令行", "api": "接口", "sdk": "SDK", "mcp": "MCP", "llm": "大模型",
    "agent": "智能体", "agents": "智能体", "prompt": "提示词", "prompts": "提示词",
    "eval": "评测", "evals": "评测", "test": "测试", "testing": "测试", "qa": "质量保障",
    "debug": "调试", "debugging": "调试", "refactor": "重构", "migration": "迁移",
    "deploy": "部署", "deployment": "部署", "infra": "基础设施", "devops": "运维",
    "docker": "Docker", "kubernetes": "Kubernetes", "k8s": "K8s", "database": "数据库",
    "db": "数据库", "sql": "SQL", "postgres": "Postgres", "redis": "Redis", "cache": "缓存",
    "queue": "队列", "storage": "存储", "file": "文件", "files": "文件",
    "pdf": "PDF", "docx": "Word", "xlsx": "Excel", "pptx": "PPT", "markdown": "Markdown",
    "docs": "文档", "doc": "文档", "document": "文档", "documents": "文档",
    "design": "设计", "ui": "界面", "ux": "体验", "figma": "Figma", "icon": "图标",
    "theme": "主题", "color": "颜色", "font": "字体", "brand": "品牌", "typography": "排版",
    "image": "图像", "images": "图像", "video": "视频", "audio": "音频", "music": "音乐",
    "gif": "GIF", "media": "媒体", "search": "搜索", "scrape": "抓取", "scraper": "抓取器",
    "crawl": "爬取", "browser": "浏览器", "playwright": "Playwright",
    "security": "安全", "auth": "认证", "oauth": "OAuth", "secrets": "密钥", "vault": "密钥库",
    "pentest": "渗透测试", "payments": "支付", "billing": "计费", "invoice": "发票",
    "finance": "金融", "valuation": "估值", "stocks": "股票", "crypto": "加密货币",
    "web3": "Web3", "blockchain": "区块链", "wallet": "钱包", "solana": "Solana",
    "evm": "EVM", "hyperliquid": "Hyperliquid", "research": "研究", "paper": "论文",
    "arxiv": "arXiv", "rss": "RSS", "osint": "开源情报", "monitoring": "监控",
    "logging": "日志", "observability": "可观测性", "analytics": "分析", "metrics": "指标",
    "automation": "自动化", "workflow": "工作流", "calendar": "日历", "email": "邮件",
    "notion": "Notion", "obsidian": "Obsidian", "jira": "Jira", "linear": "Linear",
    "github": "GitHub", "git": "Git", "issue": "议题", "issues": "议题", "pr": "PR",
    "review": "评审", "lint": "静态检查", "format": "格式化", "static": "静态",
    "hosting": "托管", "vercel": "Vercel", "netlify": "Netlify", "cloudflare": "Cloudflare",
    "supabase": "Supabase", "neon": "Neon", "turso": "Turso", "sentry": "Sentry",
    "datadog": "Datadog", "grafana": "Grafana", "langfuse": "Langfuse", "openai": "OpenAI",
    "anthropic": "Anthropic", "claude": "Claude", "gpt": "GPT", "model": "模型",
    "models": "模型", "embedding": "向量", "inference": "推理", "training": "训练",
    "finetune": "微调", "quantization": "量化", "mlops": "MLOps", "jupyter": "Jupyter",
    "notebook": "笔记本", "data": "数据", "dataset": "数据集", "spreadsheet": "表格",
    "excel": "Excel", "word": "Word", "powerpoint": "PowerPoint", "slides": "幻灯片",
    "canvas": "画布", "diagram": "图表", "chart": "图表", "sketch": "草图", "pixel": "像素",
    "art": "艺术", "comic": "漫画", "meme": "梗图", "ascii": "ASCII", "meta": "元",
    "productivity": "效率", "ops": "运维", "release": "发布", "changelog": "变更日志",
    "license": "许可证", "bundle": "打包", "install": "安装", "update": "更新",
    "sync": "同步", "upstream": "上游", "vendor": "上游聚合", "vendoring": "上游聚合",
    "hyperliquid": "Hyperliquid", "openpyxl": "openpyxl", "trading": "交易",
    "trade": "交易", "perpetual": "永续合约", "perp": "永续合约", "defi": "DeFi",
    "onchain": "链上", "on-chain": "链上", "token": "代币", "tokens": "代币",
    "smart contract": "智能合约", "contract": "合约", "wallet": "钱包", "wallets": "钱包",
    "valuation": "估值", "dcf": "DCF", "lbo": "LBO", "comps": "可比公司",
    "modeling": "建模", "model": "模型", "financial": "财务", "backtest": "回测",
    "sanctions": "制裁", "forensics": "取证", "investigation": "调查",
    "compliance": "合规", "risk": "风险", "portfolio": "投资组合", "earnings": "财报",
    "market data": "行情数据", "order book": "订单簿", "exchange": "交易所",
    "execution": "执行", "slippage": "滑点", "liquidity": "流动性",
    "subagent": "子智能体", "orchestration": "编排", "delegation": "委派",
    "playwright": "Playwright", "scraping": "抓取", "crawler": "爬虫",
    "engineering": "工程", "general": "通用", "tools": "工具", "platform": "平台",
    "memory": "记忆", "voice": "语音", "desktop": "桌面",
    # 补充：机器翻译把技术缩写/产品名当普通英文词翻（gui→“桂”、judge→“法官”、
    # repo→“回购协议”），这里钉死。产品名保持原样，缩写给开发者认得的说法。
    "gui": "图形界面", "judge": "评审", "verification": "验证", "verify": "验证",
    "blackbox": "Blackbox", "antigravity": "Antigravity", "multi-model": "多模型",
    "multi-agent": "多智能体", "subagents": "子智能体", "repos": "仓库",
    "campaign": "活动", "fan-out": "扇出", "arbitration": "仲裁", "comparison": "对比",
    "harness": "评测框架", "runtime": "运行时", "dockerfile": "Dockerfile",
    "yaml": "YAML", "json": "JSON", "csv": "CSV", "html": "HTML", "css": "CSS",
    "node": "Node.js", "python": "Python", "typescript": "TypeScript",
    "creative": "创意", "mermaid": "Mermaid", "anti-slop": "防低质",
    "animation": "动画", "architecture": "架构", "exploration": "探索",
    "ai-models": "AI 模型", "web-development": "Web 开发", "nes": "NES",
}


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _zh_tag(tag: str, glossary: dict) -> str:
    tag = str(tag).strip()
    if not tag:
        return ""
    if _has_cjk(tag):
        return tag
    key = tag.lower()
    if key in TAG_GLOSSARY:
        return TAG_GLOSSARY[key]
    if key in glossary:
        return glossary[key]
    zh = _translate(tag) or tag
    glossary[key] = zh
    return zh


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def load_cache() -> dict:
    if OUT.is_file():
        try:
            data = json.loads(OUT.read_text(encoding="utf-8"))
            if isinstance(data.get("entries"), dict):
                return data
        except Exception:
            pass
    return {"schema_version": 1, "provider": PROVIDER, "entries": {}, "tag_glossary": {}}


def _translate(text: str, target: str = "zh-CN", timeout: float = 20) -> str | None:
    """Google gtx 端点：无需 key，返回空字符串表示失败。"""
    text = " ".join(text.split())
    if not text:
        return ""
    params = urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": target, "dt": "t", "q": text})
    url = f"https://translate.googleapis.com/translate_a/single?{params}"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "koven-skills-i18n"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            segments = data[0] if data and isinstance(data[0], list) else []
            out = "".join(seg[0] for seg in segments if seg and isinstance(seg[0], str))
            return out.strip()
        except Exception:
            time.sleep(0.6 * (attempt + 1))
    return ""


def collect(root: Path) -> list[dict]:
    """返回 [{key, kind, description, tags}]，技能按 uid，插件按 plugin:/catalog: 前缀。"""
    items = []
    for skill_dir, rel in walk_skills(root):
        skill = load_skill(root, skill_dir, rel)
        entry = skill.to_index_entry()
        items.append({"key": entry["uid"], "kind": "skill", "name": skill.name,
                      "description": skill.description, "tags": list(skill.tags),
                      "category": entry["category"], "subcategory": entry["subcategory"]})
    for plugin_dir, rel in walk_plugins(root):
        plugin = load_plugin(root, plugin_dir, rel)
        items.append({"key": f"plugin:{plugin['name']}", "kind": "plugin", "name": plugin["name"],
                      "description": plugin["description"], "tags": list(plugin.get("keywords") or []),
                      "category": plugin.get("category", ""), "subcategory": plugin.get("subcategory", "")})
    catalog = root / "catalog" / "plugins.json"
    if catalog.is_file():
        try:
            payload = json.loads(catalog.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        for item in payload.get("plugins", []):
            items.append({"key": f"catalog:{item.get('name','')}", "kind": "catalog", "name": item.get("name", ""),
                          "title": item.get("title", ""), "description": item.get("description", ""),
                          "tags": [item.get("category", ""), item.get("kind", "")],
                          "category": item.get("category", ""), "subcategory": item.get("kind", "")})
    return items


def _translate_item(item: dict, cache: dict) -> tuple[str, dict | None]:
    """翻译单条，返回 (key, entry)。标签走全局词表，避免重复请求。"""
    desc_src = " ".join(str(item.get("description") or "").split())[:MAX_DESC]
    head = str(item.get("title") or item.get("name") or "")
    # 只看标题+描述：标签/领域调整不该触发整段重译
    src = f"{head}\n{desc_src}"
    entry = {
        "description_zh": (desc_src if desc_src and _has_cjk(desc_src) else
                           (_translate(desc_src) if desc_src else "")),
        "tags_zh": [],
        "src_sha": _sha(src),
        "provider": PROVIDER,
        "reviewed": False,
        "updated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    glossary = cache.setdefault("tag_glossary", {})
    for tag in item.get("tags") or []:
        zh = _zh_tag(tag, glossary)
        if zh and zh not in entry["tags_zh"]:
            entry["tags_zh"].append(zh)
    if not entry["tags_zh"]:
        for fallback in (item.get("subcategory"), item.get("category")):
            if fallback:
                zh = _zh_tag(fallback, glossary)
                if zh and zh not in entry["tags_zh"]:
                    entry["tags_zh"].append(zh)
    time.sleep(SLEEP)
    return item["key"], entry


def apply_manual(cache: dict, root: Path) -> int:
    """把 i18n/manual_zh.json 里人工/智能体写的译文覆盖进缓存（优先于机器翻译）。"""
    path = root / "i18n" / "manual_zh.json"
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    entries = cache.setdefault("entries", {})
    now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    applied = 0
    for key, zh in (data.get("descriptions") or {}).items():
        zh = str(zh).strip()
        if not zh:
            continue
        entry = entries.setdefault(key, {"tags_zh": [], "src_sha": "", "updated_at": now})
        # 内容没变就别动 updated_at：否则每周都因为时间戳造一个空提交
        touched = (entry.get("description_zh") != zh or entry.get("provider") != "hermes-agent"
                   or not entry.get("reviewed"))
        entry["description_zh"] = zh
        entry["provider"] = "hermes-agent"
        entry["reviewed"] = True
        if touched:
            entry["updated_at"] = now
            applied += 1
    return applied


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--review", nargs="*", default=[])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sync-catalog", action="store_true",
                    help="把中文写回 catalog/plugins.json（导出的 plugins-catalog.json 才有中文）")
    ap.add_argument("--apply-manual", action="store_true",
                    help="把 i18n/manual_zh.json 的人工译文覆盖进缓存")
    ap.add_argument("--retranslate-tags", action="store_true",
                    help="只重算 tags_zh（走技术词表，不重译 description）")
    args = ap.parse_args()

    cache = load_cache()
    entries = cache.setdefault("entries", {})
    items = collect(ROOT)

    if args.sync_catalog:
        cat_path = ROOT / "catalog" / "plugins.json"
        if not cat_path.is_file():
            print("catalog/plugins.json 不存在", file=sys.stderr)
            return 1
        payload = json.loads(cat_path.read_text(encoding="utf-8"))
        injected = 0
        for item in payload.get("plugins", []):
            tr = entries.get(f"catalog:{item.get('name','')}") or {}
            desc_zh = tr.get("description_zh") or ""
            tags_zh = tr.get("tags_zh") or []
            if item.get("description_zh") != desc_zh or item.get("tags_zh") != tags_zh:
                injected += 1
            item["description_zh"] = desc_zh
            item["tags_zh"] = tags_zh
            item["translation"] = {"provider": tr.get("provider", ""),
                                   "reviewed": bool(tr.get("reviewed"))}
        cat_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已把中文写回 catalog/plugins.json（{len(payload.get('plugins', []))} 条，变更 {injected}）")
        return 0

    if args.apply_manual:
        applied = apply_manual(cache, ROOT)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"人工译文已应用 {applied} 条")
        return 0

    if args.retranslate_tags:
        glossary = cache.setdefault("tag_glossary", {})
        changed = 0
        by_key = {item["key"]: item for item in items}
        for key, item in by_key.items():
            entry = entries.get(key)
            if not entry:
                continue
            tags = []
            for tag in item.get("tags") or []:
                zh = _zh_tag(tag, glossary)
                if zh and zh not in tags:
                    tags.append(zh)
            if not tags:
                for fallback in (item.get("subcategory"), item.get("category")):
                    zh = _zh_tag(fallback, glossary) if fallback else ""
                    if zh and zh not in tags:
                        tags.append(zh)
            if tags != entry.get("tags_zh"):
                entry["tags_zh"] = tags
                changed += 1
        # 静态词表是权威：缓存里与它冲突的旧译（gui→“桂”、repo→“回购协议”）直接删掉，
        # 否则下次换 key 大小写又会被回收复用。
        stale = [k for k in glossary if k.lower() in TAG_GLOSSARY and glossary[k] != TAG_GLOSSARY[k.lower()]]
        for k in stale:
            glossary.pop(k, None)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"tags_zh 重算完成，变更 {changed} 条；清理过期词表 {len(stale)} 条")
        return 0

    if args.review:
        for key in args.review:
            if key in entries:
                entries[key]["reviewed"] = True
                print(f"reviewed: {key}")
            else:
                print(f"[warn] 未找到 {key}", file=sys.stderr)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 0

    todo = []
    for item in items:
        desc_src = " ".join(str(item.get("description") or "").split())[:MAX_DESC]
        src = f"{item.get('title') or item.get('name') or ''}\n{desc_src}"
        have = entries.get(item["key"])
        if not have or have.get("src_sha") != _sha(src):
            todo.append(item)
    if args.limit:
        todo = todo[: args.limit]

    covered = len(items) - len(todo)
    print(f"条目 {len(items)}，已是最新 {covered}，待翻译 {len(todo)}")

    if args.update and todo:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for i, (key, entry) in enumerate(pool.map(lambda it: _translate_item(it, cache), todo), 1):
                if entry is not None:
                    entries[key] = entry
                if i % 25 == 0:
                    print(f"  已翻译 {i}/{len(todo)}", flush=True)
        cache["generated_at"] = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已写入 {OUT.relative_to(ROOT)}")

    if args.stats or not args.update:
        missing_desc = [i["key"] for i in items if not (entries.get(i["key"], {}) or {}).get("description_zh")]
        missing_tags = [i["key"] for i in items if not (entries.get(i["key"], {}) or {}).get("tags_zh")]
        reviewed = sum(1 for i in items if (entries.get(i["key"], {}) or {}).get("reviewed"))
        print(f"description_zh 缺失 {len(missing_desc)}，tags_zh 缺失 {len(missing_tags)}，已人工抽查 {reviewed}")
        for key in missing_desc[:5]:
            print("  missing:", key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
