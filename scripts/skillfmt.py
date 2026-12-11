"""SKILL.md 解析与技能包工具。

刻意保持零第三方依赖：优先用 PyYAML，缺失时退回内置的 frontmatter 子集解析器，
这样 CI、本地、agent 沙箱里都能跑同一套逻辑。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

try:  # 可选加速/更完整
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover
    _yaml = None

# 仓库遍历时要跳过的目录（避免把仓库级 scripts/docs 当成技能）
SKIP_DIRS = {
    ".git", ".github", ".venv", "__pycache__", "node_modules",
    "scripts", "docs", "templates",
}
# 技能包内部收集文件时要跳过的目录（技能自带的 scripts/ 必须保留！）
BUNDLE_SKIP = {".git", ".venv", "__pycache__", "node_modules", ".mypy_cache"}
SUPPORT_DIRS = ("references", "templates", "scripts", "assets", "examples")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# 领域（category）只用这张表里的值：来源是另一个维度，放 source / uid 里
DOMAINS = {
    "web3", "engineering", "devops", "data", "ml", "research", "finance", "payments",
    "documents", "design", "creative", "media", "communication", "productivity", "email",
    "security", "agents", "testing", "web", "gaming", "health", "social", "smarthome",
    "meta", "other",
}
# 上游目录名 → 领域（synonym 归一，不引入新领域）
DOMAIN_ALIASES = {
    "blockchain": "web3",
    "software-development": "engineering",
    "web-development": "web",
    "data-science": "data",
    "mlops": "ml",
    "autonomous-ai-agents": "agents",
    "dogfood": "testing",
    "note-taking": "productivity",
    "social-media": "social",
    "smart-home": "smarthome",
    "uncategorized": "other",
}


def normalise_domain(raw: str) -> str:
    raw = (raw or "").strip().lower()
    raw = DOMAIN_ALIASES.get(raw, raw)
    return raw if raw in DOMAINS else (raw or "other")


# 外部插件目录（Hermes plugin-catalog）用的分类名 → 我们的领域
CATALOG_DOMAIN_MAP = {
    "tools": "engineering",
    "platform": "engineering",
    "automation": "engineering",
    "desktop": "productivity",
    "models": "ml",
    "memory": "agents",
    "web": "web",
    "voice": "media",
    "media": "media",
    "general": "other",
    "data": "data",
    "security": "security",
    "finance": "finance",
}


def normalise_catalog_domain(raw: str) -> str:
    raw = (raw or "").strip().lower().strip('"')
    return CATALOG_DOMAIN_MAP.get(raw) or normalise_domain(raw)
FRONTMATTER_RE = re.compile(r"\n---\s*\n")

# frontmatter 允许的顶层键（其余进 extra，防止脏字段污染索引）
KNOWN_KEYS = {
    "name", "description", "version", "author", "license", "platforms",
    "metadata", "tags", "category", "allowed-tools", "allowed_tools",
    "related_skills", "homepage", "requires", "min_agent_version",
}

MAX_FILE_BYTES = 5_000_000       # 单文件上限（超出直接报错）
MAX_BUNDLE_BYTES = 20_000_000    # 单个技能包上限
MAX_FILES = 300


# --------------------------------------------------------------------------
# YAML 子集解析（PyYAML 缺失时使用）
# --------------------------------------------------------------------------
def _scan_quoted(text: str, quote: str) -> tuple[str | None, int]:
    """扫描带引号的纯量，返回 (内文, 结束引号位置)；未闭合返回 (None, -1)。"""
    i, out = 1, []
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":  # '' 是转义的单引号
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), i
            out.append(ch)
            i += 1
        else:
            if ch == "\\" and i + 1 < len(text):
                out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(text[i + 1], text[i + 1]))
                i += 2
                continue
            if ch == '"':
                return "".join(out), i
            out.append(ch)
            i += 1
    return None, -1


def _scalar(text: str):
    text = text.strip()
    if not text:
        return None
    if text[0] in ("'", '"'):
        value, _pos = _scan_quoted(text, text[0])
        if value is not None:
            return value
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_scalar(part) for part in _split_inline(inner)]
    low = text.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    # 只有「空白 + #」才算注释，避免 URL/描述里的 # 被截断
    if " #" in text:
        text = text.split(" #", 1)[0].rstrip()
    return text


def _split_inline(inner: str) -> list[str]:
    parts, buf, quote = [], "", ""
    for ch in inner:
        if quote:
            buf += ch
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
            buf += ch
        elif ch == ",":
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf)
    return [p.strip() for p in parts if p.strip()]


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _logical_lines(text: str) -> list[tuple[int, str]]:
    out = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        out.append((_indent_of(raw), raw.strip()))
    return out


def _parse_list(lines, i, indent):
    items = []
    while i < len(lines):
        lvl, content = lines[i]
        if lvl < indent or not content.startswith("- "):
            break
        items.append(_scalar(content[2:]))
        i += 1
    return items, i


BLOCK_SCALAR_RE = re.compile(r"^([|>])([+-]?)$")


def _read_block_scalar(lines, i, indent, style: str, chomp: str) -> tuple[str, int]:
    """`key: |` / `key: >-` 折叠块：吃缩进更深的连续行。"""
    block = []
    while i < len(lines) and lines[i][0] > indent:
        block.append(lines[i][1])
        i += 1
    if style == "|":
        text = "\n".join(block)
    else:  # '>' 折叠：单换行变空格，空行变换行
        parts, buf = [], []
        for line in block:
            if line:
                buf.append(line)
            else:
                parts.append(" ".join(buf))
                buf = []
        if buf:
            parts.append(" ".join(buf))
        text = "\n".join(parts)
    if chomp == "-":
        return text.rstrip("\n"), i
    if chomp == "+":
        return text + "\n", i
    return text + "\n", i


def _parse_map(lines, i, indent):
    result: dict = {}
    while i < len(lines):
        lvl, content = lines[i]
        if lvl < indent:
            break
        if lvl > indent:
            i += 1
            continue
        if content.startswith("- "):
            break
        key, sep, rest = content.partition(":")
        if not sep:
            i += 1
            continue
        key = key.strip()
        rest = rest.strip()
        block = BLOCK_SCALAR_RE.match(rest)
        if block:
            value, i = _read_block_scalar(lines, i + 1, lvl, block.group(1), block.group(2))
            result[key] = value.rstrip("\n") if block.group(2) == "-" else value
            continue
        if rest and rest[0] in ("'", '"'):
            quote = rest[0]
            joined, j = rest, i + 1
            # 引号跨行的纯量：续行缩进更深，直到引号闭合
            while _scan_quoted(joined, quote)[0] is None and j < len(lines) and lines[j][0] > lvl:
                joined += " " + lines[j][1]
                j += 1
            value, _pos = _scan_quoted(joined, quote)
            if value is not None:
                result[key] = value
                i = j
                continue
        if rest:
            value = _scalar(rest)
            # YAML 的普通纯量可以续行（缩进更深、不是 key、不是列表项）
            j, cont = i + 1, []
            while (j < len(lines) and lines[j][0] > lvl
                   and not lines[j][1].startswith("- ")
                   and not re.match(r"^[A-Za-z0-9_.\-]+:(\s|$)", lines[j][1])):
                cont.append(lines[j][1])
                j += 1
            if cont and isinstance(value, str):
                value = " ".join([value, *cont])
            result[key] = value
            i = j
            continue
        nxt = i + 1
        if nxt < len(lines) and lines[nxt][0] >= lvl and lines[nxt][1].startswith("- "):
            result[key], i = _parse_list(lines, nxt, lines[nxt][0])
        elif nxt < len(lines) and lines[nxt][0] > lvl:
            result[key], i = _parse_map(lines, nxt, lines[nxt][0])
        else:
            result[key] = None
            i += 1
    return result, i


def _mini_yaml(text: str) -> dict:
    lines = _logical_lines(text)
    if not lines:
        return {}
    parsed, _ = _parse_map(lines, 0, lines[0][0])
    return parsed if isinstance(parsed, dict) else {}


def parse_yaml(text: str) -> dict:
    stripped = text.lstrip()
    if stripped.startswith("{"):  # 有些 .yaml 其实是 JSON 文档
        import json
        try:
            data = json.loads(stripped)
            return data if isinstance(data, dict) else {}
        except Exception:
            pass
    if _yaml is not None:
        try:
            parsed = _yaml.safe_load(text)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            pass
    return _mini_yaml(text)


# --------------------------------------------------------------------------
# SKILL.md
# --------------------------------------------------------------------------
def split_frontmatter(text: str) -> tuple[dict, str]:
    text = text.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text
    match = FRONTMATTER_RE.search(text[3:])
    if not match:
        return {}, text
    fm_raw = text[3: match.start() + 3]
    body = text[match.end() + 3:]
    return parse_yaml(fm_raw), body


@dataclass
class Skill:
    name: str
    description: str
    path: str                      # 仓库相对路径，如 skills/meta/skill-authoring
    category: str
    source: str                    # koven | vendor:<owner/repo>
    trust_level: str = "trusted"   # builtin | trusted | community
    frontmatter: dict = field(default_factory=dict)
    body: str = ""
    files: list[dict] = field(default_factory=list)   # [{path, bytes, sha256}]
    tags: list[str] = field(default_factory=list)
    upstream: dict | None = None

    @property
    def bundle_sha256(self) -> str:
        return hash_files(self.files)

    @property
    def source_slug(self) -> str:
        """来源标签：自有技能是 `koven`，vendored 是 sources.json 里的 slug。"""
        if isinstance(self.upstream, dict) and self.upstream.get("slug"):
            return str(self.upstream["slug"])
        return "koven"

    def to_index_entry(self) -> dict:
        fm = self.frontmatter
        meta = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
        hermes_meta = meta.get("hermes") if isinstance(meta.get("hermes"), dict) else {}
        entry = {
            "kind": "skill",
            "name": self.name,
            "description": self.description,
            "source": self.source,
            "identifier": f"{self.category}/{self.name}",
            "uid": f"{self.source_slug}/{self.category}/{self.name}",
            "trust_level": self.trust_level,
            "category": self.category,
            "subcategory": str(hermes_meta.get("subcategory") or fm.get("subcategory")
                               or fine_kind({"name": self.name, "description": self.description,
                                             "tags": self.tags})),
            "path": self.path,
            "tags": self.tags,
            "version": str(fm.get("version") or ""),
            "license": str(fm.get("license") or hermes_meta.get("license")
                           or (self.upstream or {}).get("license") or "NOASSERTION"),
            "author": str(fm.get("author") or ""),
            "platforms": fm.get("platforms") or [],
            "files": [f["path"] for f in sorted(self.files, key=lambda x: x["path"])],
            "bytes": sum(f["bytes"] for f in self.files),
            "bundle_sha256": self.bundle_sha256,
        }
        if hermes_meta.get("homepage"):
            entry["homepage"] = hermes_meta["homepage"]
        if self.upstream:
            entry["upstream"] = self.upstream
        return entry


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_files(files: list[dict]) -> str:
    """对 [{'path','sha256'}] 排序后做内容哈希：内容变则哈希变，可当版本号用。"""
    h = hashlib.sha256()
    for item in sorted(files, key=lambda x: x["path"]):
        h.update(item["path"].encode())
        h.update(b"\0")
        h.update(item["sha256"].encode())
        h.update(b"\n")
    return h.hexdigest()


# --------------------------------------------------------------------------
# 插件 / 连接器（Agent Plugins 1.0.0 形状）
# --------------------------------------------------------------------------
PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
KOVEN_EXTENSION = "com.koven.manifest"
HERMES_EXTENSION = "com.nousresearch.hermes"
PLUGIN_FIELDS = {"$schema", "name", "version", "description", "author", "homepage",
                 "repository", "license", "keywords", "extensions"}
CONNECTOR_FIELDS = {"slug", "name", "description", "category", "transport", "url", "command",
                    "args", "auth", "docs", "verified_at", "vendor", "logo", "tags"}


def _read_json(path: Path) -> dict:
    import json
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_plugin(root: Path, plugin_dir: Path, rel: str) -> dict:
    manifest = _read_json(plugin_dir / "plugin.json")
    ext = manifest.get("extensions") if isinstance(manifest.get("extensions"), dict) else {}
    koven = ext.get(KOVEN_EXTENSION) if isinstance(ext.get(KOVEN_EXTENSION), dict) else {}
    hermes = ext.get(HERMES_EXTENSION) if isinstance(ext.get(HERMES_EXTENSION), dict) else {}
    files = bundle_files(plugin_dir)
    mcp = _read_json(plugin_dir / "mcp.json")
    return {
        "kind": "plugin",
        "name": str(manifest.get("name") or plugin_dir.name),
        "description": str(manifest.get("description") or ""),
        "identifier": f"plugins/{plugin_dir.name}",
        "source": "koven",
        "trust_level": "trusted",
        "path": rel,
        "category": "meta",
        "subcategory": "bundle",
        "version": str(manifest.get("version") or ""),
        "license": str(manifest.get("license") or ""),
        "author": str((manifest.get("author") or {}).get("name") if isinstance(manifest.get("author"), dict)
                      else (manifest.get("author") or "")),
        "keywords": manifest.get("keywords") or [],
        "skills": list(koven.get("skills") or hermes.get("skills") or []),
        "connectors": list(koven.get("connectors") or hermes.get("connectors") or []),
        "mcp_servers": sorted((mcp.get("mcpServers") or {}).keys()),
        "files": [f["path"] for f in sorted(files, key=lambda x: x["path"])],
        "bytes": sum(f["bytes"] for f in files),
        "bundle_sha256": hash_files(files),
    }


def load_connector(root: Path, conn_dir: Path, rel: str) -> dict:
    meta = _read_json(conn_dir / "connector.json")
    files = bundle_files(conn_dir)
    mcp = _read_json(conn_dir / "mcp.json")
    servers = mcp.get("mcpServers") or {}
    server = next(iter(servers.values()), {}) if isinstance(servers, dict) else {}
    entry = {
        "kind": "connector",
        "name": str(meta.get("name") or conn_dir.name),
        "description": str(meta.get("description") or ""),
        "identifier": f"connectors/{conn_dir.name}",
        "source": "koven",
        "trust_level": "trusted",
        "path": rel,
        "slug": str(meta.get("slug") or conn_dir.name),
        "category": str(meta.get("category") or "other"),
        "transport": str(meta.get("transport") or server.get("type") or ""),
        "auth": str(meta.get("auth") or ""),
        "docs": str(meta.get("docs") or ""),
        "vendor": str(meta.get("vendor") or ""),
        "verified_at": str(meta.get("verified_at") or ""),
        "tags": [str(t) for t in (meta.get("tags") or [])],
        "mcp_server": dict(server),
        "files": [f["path"] for f in sorted(files, key=lambda x: x["path"])],
        "bundle_sha256": hash_files(files),
    }
    if server.get("url"):
        entry["url"] = server["url"]
    if server.get("command"):
        entry["command"] = " ".join([server["command"], *(server.get("args") or [])])
    return entry


def walk_plugins(root: Path) -> list[tuple[Path, str]]:
    found = []
    for manifest in sorted((root / "plugins").glob("*/plugin.json")):
        rel = manifest.parent.relative_to(root).as_posix()
        found.append((manifest.parent, rel))
    return found


def walk_connectors(root: Path) -> list[tuple[Path, str]]:
    found = []
    conn_root = root / "connectors"
    if not conn_root.is_dir():
        return found
    for meta in sorted(conn_root.glob("*/connector.json")):
        rel = meta.parent.relative_to(root).as_posix()
        found.append((meta.parent, rel))
    return found


def bundle_files(skill_dir: Path) -> list[dict]:
    files = []
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if any(part in BUNDLE_SKIP for part in path.relative_to(skill_dir).parts):
            continue
        rel = path.relative_to(skill_dir).as_posix()
        files.append({"path": rel, "bytes": path.stat().st_size, "sha256": _sha256_file(path)})
    return files


def source_for_path(rel_dir: str, root: Path) -> tuple[str, str, str, int | None]:
    """从路径推导 (source, category, trust_level, vendor 深度)。

    skills/<category>/<name>            -> koven
    vendors/<owner>__<repo>/<category>/<name> -> vendor:<owner>/<repo>
    """
    parts = Path(rel_dir).parts
    if parts and parts[0] == "vendors" and len(parts) >= 4:
        owner_repo = parts[1].replace("__", "/", 1)
        return f"vendor:{owner_repo}", parts[2], "community", 3
    if parts and parts[0] == "skills" and len(parts) >= 3:
        return "koven", parts[1], "trusted", 2
    if parts and parts[0] == "skills" and len(parts) == 2:
        return "koven", "uncategorized", "trusted", 1
    return "koven", "uncategorized", "trusted", 1


def walk_skills(root: Path) -> list[tuple[Path, str]]:
    """返回 [(技能目录, 仓库相对路径)]。"""
    root = Path(root)
    found = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        rel_parts = skill_md.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        skill_dir = skill_md.parent
        rel = skill_dir.relative_to(root).as_posix()
        if rel == ".":
            continue
        found.append((skill_dir, rel))
    return found


def load_skill(root: Path, skill_dir: Path, rel_dir: str) -> Skill:
    md_path = skill_dir / "SKILL.md"
    fm, body = split_frontmatter(md_path.read_text(encoding="utf-8"))
    source, category, trust, _ = source_for_path(rel_dir, Path(root))

    meta = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
    hermes_meta = meta.get("hermes") if isinstance(meta.get("hermes"), dict) else {}

    tags = fm.get("tags") or hermes_meta.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    # 自有技能允许 frontmatter 覆盖领域；vendored 以目录为准（上游 frontmatter 不可控）
    fm_category = fm.get("category") or hermes_meta.get("category")
    category = normalise_domain(str(fm_category or category) if source == "koven" else category)

    upstream = None
    upstream_file = skill_dir / "UPSTREAM.json"
    if upstream_file.is_file():
        import json
        try:
            upstream = json.loads(upstream_file.read_text(encoding="utf-8"))
        except Exception:
            upstream = None

    return Skill(
        name=str(fm.get("name") or skill_dir.name),
        # YAML 折行会把描述拆成多行：索引/校验统一折叠成单行
        description=" ".join(str(fm.get("description") or "").split()),
        path=rel_dir,
        category=category,
        source=source,
        trust_level=trust,
        frontmatter=fm,
        body=body,
        files=bundle_files(skill_dir),
        tags=[str(t) for t in tags],
        upstream=upstream,
    )


# 领域内细分类关键词（先匹配先赢）
FINE_KINDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 关键词按「词边界」匹配：research 不会被 search 吃掉，login 不会命中 log
    ("finance-modeling", ("dcf", "lbo", "comps", "valuation", "3-statement", "three-statement",
                          "financial model", "merger model", "cap table", "irr", "ebitda",
                          "polymarket", "equity research", "portfolio", "earnings")),
    ("trading", ("trading", "trade", "backtest", "order", "orders", "position", "positions",
                 "slippage", "liquidity", "market data", "perpetual", "funding rate")),
    ("chain", ("evm", "solana", "onchain", "on-chain", "wallet", "defi", "smart contract",
               "hyperliquid", "bridge", "token standard")),
    ("research", ("research", "papers", "paper", "arxiv", "literature", "citation", "citations",
                  "osint", "rss", "feeds", "blog watcher", "web research", "scraping research")),
    ("testing", ("testing", "test", "tests", "e2e", "qa", "test suite", "regression")),
    ("agents", ("subagent", "subagents", "orchestration", "delegation", "multi-agent",
                "agent framework", "agent runtime")),
    ("database", ("postgres", "postgresql", "mysql", "sqlite", "redis", "mongodb", "clickhouse",
                  "database", "databases", "sql", "neon", "supabase", "turso", "prisma", "orm")),
    ("deploy", ("deploy", "deploys", "deployment", "vercel", "netlify", "railway", "cloudflare",
                "kubernetes", "k8s", "docker", "heroku", "fly.io", "render", "terraform")),
    ("monitoring", ("sentry", "datadog", "monitoring", "observability", "apm", "grafana",
                    "logs", "logging", "trace", "tracing", "alerting", "incident", "uptime",
                    "opentelemetry", "langfuse")),
    ("payments", ("stripe", "payment", "payments", "billing", "invoice", "subscription",
                  "checkout", "paddle", "paypal")),
    ("design", ("figma", "design", "designs", "font", "fonts", "theme", "themes", "icon", "icons",
                "color", "colors", "brand", "typography", "layout")),
    ("docs", ("notion", "docs", "wiki", "confluence", "pdf", "markdown", "knowledge base",
              "document", "documents", "docx", "pptx", "xlsx", "slides")),
    ("comms", ("slack", "discord", "telegram", "email", "gmail", "outlook", "messages", "chat",
               "sms", "twilio", "meeting", "meetings", "calendar invites")),
    ("search", ("search", "searches", "algolia", "elasticsearch", "meilisearch", "typesense",
                "tavily", "exa", "semantic search", "vector search")),
    ("browser", ("browser", "playwright", "puppeteer", "selenium", "scrape", "scraper", "scraping",
                 "crawl", "crawler")),
    ("media", ("image", "images", "video", "videos", "audio", "music", "ffmpeg", "youtube",
               "tiktok", "gif", "podcast", "voice", "text-to-speech")),
    ("analytics", ("analytics", "metrics", "ga4", "amplitude", "mixpanel", "posthog", "segment",
                   "plausible", "dashboard")),
    ("security", ("security", "auth", "oauth", "secrets", "vault", "1password", "pentest",
                  "vulnerability", "sso", "encryption")),
    ("ai-models", ("llm", "llms", "openai", "anthropic", "embedding", "embeddings", "inference",
                   "gpt", "claude", "huggingface", "fine-tune", "finetune", "quantization",
                   "vllm", "ollama", "model serving")),
    ("storage", ("s3", "storage", "bucket", "buckets", "upload", "drive", "dropbox", "filesystem")),
    ("devtools", ("github", "gitlab", "git", "issue", "issues", "pull request", "code review",
                  "lint", "linter", "ci", "continuous integration", "linear", "jira",
                  "refactor", "debugger")),
    ("productivity", ("calendar", "task", "tasks", "todo", "notes", "note", "kanban",
                      "project management", "asana", "trello", "reminder", "reminders")),
    ("travel", ("flight", "flights", "hotel", "hotels", "travel", "trip", "trips", "booking",
                "parcel", "parcels", "shipping", "logistics")),
    ("shopping", ("shop", "shopping", "retail", "marketplace", "ecommerce", "e-commerce",
                  "product search", "resale", "coupon", "deals")),
    ("education", ("student", "students", "school", "exam", "exams", "course", "courses",
                   "learning", "tutor", "study", "curriculum", "phonics")),
    ("marketing", ("marketing", "campaign", "campaigns", "seo", "ads", "social media",
                   "content calendar", "crm", "hubspot", "mailchimp")),
)

_WORD_RE_CACHE: dict[str, re.Pattern] = {}


def _matches_keyword(haystack: str, word: str) -> bool:
    pattern = _WORD_RE_CACHE.get(word)
    if pattern is None:
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])")
        _WORD_RE_CACHE[word] = pattern
    return pattern.search(haystack) is not None


def fine_kind(source) -> str:
    """领域内细分类：接受 dict（技能/插件条目）或纯文本，关键词先匹配先赢。"""
    if isinstance(source, dict):
        text = " ".join(str(source.get(k, "")) for k in ("name", "title", "description"))
        text += " " + " ".join(str(t) for t in (source.get("tags") or []))
    else:
        text = str(source)
    haystack = text.lower()
    for kind, keywords in FINE_KINDS:
        if any(_matches_keyword(haystack, word) for word in keywords):
            return kind
    return "other"
