"""技能仓库校验器：frontmatter、命名、链接、体积、疑似密钥、脚本语法。

用法：
    python3 scripts/validate.py            # 全部检查，有 error 则退出码 1
    python3 scripts/validate.py --json     # 机器可读
    python3 scripts/validate.py --strict   # warning 也算失败（发布前用）
"""

from __future__ import annotations

import argparse
import json
import py_compile
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import (  # noqa: E402
    CONNECTOR_FIELDS, DOMAINS, KNOWN_KEYS, MCP_SCHEMA, MAX_BUNDLE_BYTES, MAX_FILE_BYTES, MAX_FILES,
    NAME_RE, PLUGIN_FIELDS, PLUGIN_SCHEMA, load_plugin, load_skill, source_for_path, walk_connectors,
    walk_plugins, walk_skills,
)

ROOT = Path(__file__).resolve().parent.parent

SUPPORT_REF_RE = re.compile(
    r"(?<![\w/])(?:references|templates|scripts|assets|examples)/[A-Za-z0-9._\-/]+", re.MULTILINE)
SAMEDIR_REF_RE = re.compile(r"\]\((?:\./)?([A-Za-z0-9][A-Za-z0-9._-]*\.(?:md|py|sh|json|yaml|yml|txt|js|ts))\)")
SECRET_PATTERNS = (
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "GitHub token"),
    (re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"), "OpenAI 风格密钥"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "私钥"),
    (re.compile(r"\b\d{9,10}:AA[A-Za-z0-9_-]{30,}\b"), "Telegram bot token"),
)
PLACEHOLDER_RE = re.compile(r"(x{4,}|\.\.\.|<[^>]+>|\$\{|\{\{|YOUR_|your_)", re.IGNORECASE)

# vendors/ 下这些 warning 降级为 info（上游作者风格，不由我们控制）
VENDOR_IGNORED_WARNINGS = {"W006", "W012", "W017", "W018", "W014", "W011"}
# 上游技能里常见「运行后才会生成的产物路径」被写成 scripts/…、examples/…；
# 我们改不了上游，也不该让 CI 因为上游的死链红掉——降级为 info，保留记录。
VENDOR_TOLERATED_ERRORS = {"E008"}


class Report:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, severity: str, code: str, path: str, msg: str) -> None:
        self.items.append({"severity": severity, "code": code, "path": path, "message": msg})

    def error(self, code: str, path: str, msg: str) -> None:
        self.add("error", code, path, msg)

    def warn(self, code: str, path: str, msg: str) -> None:
        self.add("warning", code, path, msg)

    @property
    def errors(self) -> list[dict]:
        return [i for i in self.items if i["severity"] == "error"]

    @property
    def warnings(self) -> list[dict]:
        return [i for i in self.items if i["severity"] == "warning"]


def _check_frontmatter(raw_fm: dict, skill, rel: str, report: Report) -> None:
    if not raw_fm:
        report.error("E001", rel, "SKILL.md 缺少 YAML frontmatter")
        return
    name = raw_fm.get("name")
    if not name:
        report.error("E002", rel, "frontmatter 缺少 name")
    else:
        if not NAME_RE.match(str(name)):
            report.error("E004", rel, f"name 需为小写 kebab-case（≤64 字符）：{name!r}")
        if str(name) != Path(rel).name:
            report.error("E003", rel, f"name={name!r} 与目录名 {Path(rel).name!r} 不一致")
    desc = skill.description
    if not desc:
        report.error("E005", rel, "frontmatter 缺少 description")
    else:
        length = len(str(desc))
        if length > 160:
            report.warn("W006", rel, f"description 过长（{length} 字符），建议 ≤60 字符、正文再展开")
    for key in raw_fm:
        if key not in KNOWN_KEYS:
            report.warn("W011", rel, f"frontmatter 未知字段 {key!r}（会被忽略，确认是否需要）")
    if not raw_fm.get("version"):
        report.warn("W017", rel, "建议补 version（用于消费方判断更新）")
    if not skill.tags:
        report.warn("W012", rel, "缺少 metadata.hermes.tags，检索命中率会变差")
    if not raw_fm.get("license"):
        report.warn("W018", rel, "建议补 license（聚合/分发时需要）")


def _check_body(skill, rel: str, report: Report, root: Path) -> None:
    body = skill.body.strip()
    if not body:
        report.error("E007", rel, "SKILL.md 正文为空")
        return
    if len(body.splitlines()) > 2000:
        report.warn("W014", rel, f"正文 {len(body.splitlines())} 行，超出 2000 行应拆到 references/")

    rel_paths = {f["path"] for f in skill.files}
    text = skill.body

    def _resolves(candidate: str) -> bool:
        # 技能包内相对路径优先；其次是仓库相对路径（仓库级 scripts/、docs/ 等）
        return candidate in rel_paths or (root / candidate).is_file()

    for match in SUPPORT_REF_RE.finditer(text):
        candidate = match.group(0).rstrip(".,;:）)")
        if any(ch in candidate for ch in "*?<>") or candidate.endswith("/"):
            continue
        if not _resolves(candidate):
            report.error("E008", rel, f"正文引用了不存在的文件：{candidate}")
    for match in SAMEDIR_REF_RE.finditer(text):
        candidate = match.group(1)
        if candidate.casefold() == "skill.md":
            continue
        if not _resolves(candidate):
            report.error("E008", rel, f"正文引用了不存在的同级文件：{candidate}")


def _check_size(skill, rel: str, report: Report) -> None:
    total = sum(f["bytes"] for f in skill.files)
    if len(skill.files) > MAX_FILES:
        report.error("E009", rel, f"技能包文件数 {len(skill.files)} 超过上限 {MAX_FILES}")
    if total > MAX_BUNDLE_BYTES:
        report.error("E009", rel, f"技能包 {total} 字节超过上限 {MAX_BUNDLE_BYTES}")
    for item in skill.files:
        if item["bytes"] > MAX_FILE_BYTES:
            report.error("E009", rel, f"{item['path']} 单文件过大（{item['bytes']} 字节）")


def _check_secrets(skill, skill_dir: Path, rel: str, report: Report) -> None:
    for item in skill.files:
        path = skill_dir / item["path"]
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".zip", ".woff", ".woff2"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for pattern, label in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                if PLACEHOLDER_RE.search(match.group(0)):
                    continue
                report.error("E010", f"{rel}/{item['path']}", f"疑似 {label} 泄漏：{match.group(0)[:12]}…")
                break


def _check_scripts(skill, skill_dir: Path, rel: str, report: Report) -> None:
    for item in skill.files:
        if not item["path"].endswith(".py"):
            continue
        path = skill_dir / item["path"]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                py_compile.compile(str(path), cfile=str(Path(tmp) / "out.pyc"), doraise=True)
        except py_compile.PyCompileError as exc:
            report.error("E019", f"{rel}/{item['path']}", f"Python 语法错误：{exc.msg.splitlines()[-1]}")


def _check_vendor(skill, skill_dir: Path, rel: str, report: Report) -> None:
    if not rel.startswith("vendors/"):
        return
    if not (skill_dir / "UPSTREAM.json").is_file():
        report.error("E016", rel, "vendors/ 下的技能必须带 UPSTREAM.json 记录来源与 commit")


def _load_json(path: Path, rel: str, report: Report, label: str) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        report.error("E030", rel, f"缺少 {label}")
        return None
    except json.JSONDecodeError as exc:
        report.error("E031", rel, f"{label} 不是合法 JSON：{exc.msg} (line {exc.lineno})")
        return None
    return data if isinstance(data, dict) else None


def _check_plugin(root: Path, plugin_dir: Path, rel: str, report: Report,
                  skill_ids: set[str], connector_ids: set[str]) -> None:
    manifest = _load_json(plugin_dir / "plugin.json", rel, report, "plugin.json")
    if manifest is None:
        return
    if manifest.get("$schema") != PLUGIN_SCHEMA:
        report.error("E032", rel, f"plugin.json 的 $schema 必须是 {PLUGIN_SCHEMA}")
    name = manifest.get("name")
    if not isinstance(name, str) or not name or name != plugin_dir.name:
        report.error("E033", rel, f"name 必须等于目录名（{plugin_dir.name}）")
    elif not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", name) or "--" in name:
        report.error("E033", rel, f"name 不符合 Agent Plugins 约束：{name!r}")
    for key in manifest:
        if key not in PLUGIN_FIELDS:
            report.warn("W034", rel, f"plugin.json 未知顶层字段 {key!r}")
    if not manifest.get("description"):
        report.warn("W035", rel, "plugin.json 缺 description（列表页会空白）")
    if not manifest.get("version"):
        report.warn("W017", rel, "plugin.json 缺 version")

    ext = manifest.get("extensions") if isinstance(manifest.get("extensions"), dict) else {}
    koven = ext.get("com.koven.manifest") if isinstance(ext.get("com.koven.manifest"), dict) else {}
    for ref in koven.get("skills") or []:
        if ref not in skill_ids:
            report.error("E036", rel, f"引用了不存在的技能：{ref}")
    for ref in koven.get("connectors") or []:
        if ref not in connector_ids:
            report.error("E037", rel, f"引用了不存在的连接器：{ref}")


def _check_connector(conn_dir: Path, rel: str, report: Report) -> None:
    meta = _load_json(conn_dir / "connector.json", rel, report, "connector.json")
    if meta is None:
        return
    slug = meta.get("slug")
    if slug != conn_dir.name:
        report.error("E040", rel, f"slug 必须等于目录名（{conn_dir.name}）")
    elif not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(slug)):
        report.error("E040", rel, f"slug 只能小写字母数字和连字符：{slug!r}")
    for field in ("name", "description"):
        if not meta.get(field):
            report.error("E041", rel, f"connector.json 缺 {field}")
    docs = meta.get("docs")
    if not docs or not str(docs).startswith("https://"):
        report.error("E042", rel, "docs 必须是 https:// 链接（溯源用）")
    for key in meta:
        if key not in CONNECTOR_FIELDS:
            report.warn("W043", rel, f"connector.json 未知字段 {key!r}")

    mcp = _load_json(conn_dir / "mcp.json", rel, report, "mcp.json")
    if mcp is None:
        return
    if mcp.get("$schema") != MCP_SCHEMA:
        report.error("E044", rel, f"mcp.json 的 $schema 必须是 {MCP_SCHEMA}")
    servers = mcp.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        report.error("E045", rel, "mcp.json 缺 mcpServers")
        return
    if set(servers) != {slug}:
        report.error("E046", rel, f"mcpServers 必须只有一个条目且名为 {slug}，实际 {sorted(servers)}")
    server = next(iter(servers.values()))
    transport = server.get("type")
    if transport not in ("stdio", "streamable-http", "sse"):
        report.error("E047", rel, f"不支持的 transport：{transport!r}")
    if transport == "stdio":
        if not server.get("command"):
            report.error("E047", rel, "stdio 服务器缺 command")
    else:
        url = str(server.get("url") or "")
        if not url.startswith("https://"):
            report.error("E048", rel, f"远程服务器 url 必须是 https://（实际 {url!r}）")
    if meta.get("transport") and meta["transport"] != transport:
        report.error("E049", rel, f"connector.json transport={meta['transport']} 与 mcp.json type={transport} 不一致")


def _check_catalog(root: Path, report: Report) -> None:
    path = root / "catalog" / "plugins.json"
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.error("E050", "catalog/plugins.json", f"不是合法 JSON：{exc.msg}")
        return
    plugins = data.get("plugins") or []
    if data.get("count") != len(plugins):
        report.error("E051", "catalog/plugins.json", f"count={data.get('count')} 与实际条目 {len(plugins)} 不一致")
    seen = set()
    for item in plugins:
        name = str(item.get("name") or "")
        where = f"catalog/plugins.json#{name}"
        if not name:
            report.error("E052", where, "缺 name")
        try:
            curation = json.loads((ROOT / "catalog" / "curation.json").read_text(encoding="utf-8"))
            allowed = {n for spec in (curation.get("capabilities") or {}).values()
                       for n in (spec.get("keep") or [])}
        except Exception:
            allowed = set()
        if allowed and name not in allowed:
            report.error("E054", where, "不在 catalog/curation.json 白名单里（按能力收录，先加白名单再收录）")
        if item.get("portable") is False:
            report.error("E053", where,
                         "Koven 只用声明式能力（skills/commands/agents/MCP），"
                         "需要宿主运行时的插件不应收录")
        elif name in seen:
            report.error("E052", where, "重名")
        seen.add(name)
        if not str(item.get("repo") or "").startswith("https://"):
            report.error("E053", where, "repo 必须是 https:// 链接")
        if not re.fullmatch(r"[0-9a-f]{40}", str(item.get("sha") or "")):
            report.error("E054", where, "sha 必须是 40 位小写 commit sha（不能用分支/短 sha）")
        if item.get("tier") not in ("official", "verified", "community"):
            report.error("E055", where, f"tier 非法：{item.get('tier')!r}")
        if item.get("category") not in DOMAINS:
            report.error("E056", where, f"category {item.get('category')!r} 不在领域表里")
        if not item.get("manifest_path") and item.get("manifest") != "unknown":
            report.error("E057", where, "缺 manifest_path（plugin.json / plugin.yaml / .claude-plugin/plugin.json）")
        elif item.get("manifest") == "unknown":
            report.warn("W061", where, "探测不到清单文件（网络或路径问题），已标为 unknown，市场应视为不可安装")
        if item.get("portable") is not None and not isinstance(item.get("portable"), bool):
            report.error("E058", where, "portable 必须是布尔值")
        if item.get("portable") and not str(item.get("manifest_path", "")).endswith("plugin.json"):
            report.error("E059", where, "portable=true 但 manifest_path 不是 plugin.json")
        if item.get("tier") == "official" and item.get("category") == "other":
            report.warn("W060", where, "官方插件没有领域（category=other），市场不会展示")


def _check_i18n(root: Path, report: Report) -> None:
    """中文化字段必须齐全：description_zh 与 tags_zh 非空，且不能是未翻译的英文原文。"""
    path = root / "i18n" / "zh.json"
    if not path.is_file():
        report.error("E070", "i18n/zh.json", "缺中文翻译缓存，运行 python3 scripts/i18n.py --update")
        return
    try:
        entries = (json.loads(path.read_text(encoding="utf-8")) or {}).get("entries") or {}
    except json.JSONDecodeError as exc:
        report.error("E070", "i18n/zh.json", f"不是合法 JSON：{exc.msg}")
        return

    def has_cjk(text: str) -> bool:
        return any("\u4e00" <= ch <= "\u9fff" for ch in text)

    checks = []
    for skill_dir, rel in walk_skills(root):
        skill = load_skill(root, skill_dir, rel)
        uid = f"{skill.source_slug}/{skill.category}/{skill.name}"
        checks.append((f"skill:{uid}", uid, skill.description))
    for plugin_dir, rel in walk_plugins(root):
        plugin = load_plugin(root, plugin_dir, rel)
        checks.append((f"plugin:{plugin['name']}", f"plugin:{plugin['name']}", plugin["description"]))
    catalog_path = root / "catalog" / "plugins.json"
    if catalog_path.is_file():
        try:
            payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        for item in payload.get("plugins", []):
            checks.append((f"catalog:{item.get('name','')}", f"catalog:{item.get('name','')}",
                           item.get("description", "")))

    for label, key, source_desc in checks:
        tr = entries.get(key) or {}
        desc_zh = str(tr.get("description_zh") or "").strip()
        tags_zh = tr.get("tags_zh") or []
        if not desc_zh:
            report.error("E070", label, "缺 description_zh")
        elif not has_cjk(desc_zh):
            report.error("E072", label, "description_zh 里没有中文（可能没翻译成功）")
        elif source_desc and desc_zh.strip() == " ".join(source_desc.split()).strip():
            # 原文本来就是中文（信息图/漫画这类上游自带中文）时不算未翻译
            if not has_cjk(source_desc):
                report.warn("W073", label, "description_zh 与英文原文相同，疑似未翻译")
        if not tags_zh:
            report.error("E071", label, "缺 tags_zh")


def run(root: Path = ROOT) -> Report:
    report = Report()
    seen: dict[str, str] = {}
    identifiers: set[str] = set()
    skills = walk_skills(root)
    if not skills:
        report.error("E000", ".", "没有找到任何技能（skills/<category>/<name>/SKILL.md）")
        return report
    for skill_dir, rel in skills:
        try:
            skill = load_skill(root, skill_dir, rel)
        except Exception as exc:
            report.error("E020", rel, f"无法解析：{exc}")
            continue
        _check_frontmatter(skill.frontmatter, skill, rel, report)
        _check_body(skill, rel, report, root)
        _check_size(skill, rel, report)
        _check_secrets(skill, skill_dir, rel, report)
        _check_scripts(skill, skill_dir, rel, report)
        _check_vendor(skill, skill_dir, rel, report)

        if rel.startswith("vendors/"):
            # 上游元数据不在我们控制范围内：只保留「安全/形状」类 error，
            # 作者风格类 warning（描述长度、version、tags、license）不算失败。
            for item in report.items:
                if item["path"] == rel and item["code"] in VENDOR_IGNORED_WARNINGS:
                    item["severity"] = "info"
                elif item["path"] == rel and item["code"] in VENDOR_TOLERATED_ERRORS:
                    item["severity"] = "info"
                    item["message"] = "上游死链（不改上游，仅记录）：" + item["message"]

        uid = f"{skill.source_slug}/{skill.category}/{skill.name}"
        if uid in seen:
            report.error("E013", rel, f"uid {uid!r} 与 {seen[uid]} 冲突（同来源、同领域、同名）")
        else:
            seen[uid] = rel
        identifiers.add(f"{skill.category}/{skill.name}")
        if skill.category not in DOMAINS:
            report.error("E014", rel, f"category {skill.category!r} 不在领域表里（见 skillfmt.DOMAINS）")
        elif skill.category == "other":
            report.error("E060", rel, "category=other 不被市场展示；请归到具体领域（docs/TAXONOMY.md）")

    connector_dirs = walk_connectors(root)
    connector_ids = {rel.rsplit("/", 1)[-1] for _, rel in connector_dirs}
    for plugin_dir, rel in walk_plugins(root):
        _check_plugin(root, plugin_dir, rel, report, identifiers, connector_ids)
    for conn_dir, rel in connector_dirs:
        _check_connector(conn_dir, rel, report)
    _check_catalog(root, report)
    _check_i18n(root, report)
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args()

    report = run(Path(args.root))
    if args.json:
        print(json.dumps({"errors": report.errors, "warnings": report.warnings}, ensure_ascii=False, indent=1))
    else:
        for item in report.items:
            tag = {"error": "ERROR", "warning": "warn ", "info": "info "}[item["severity"]]
            print(f"{tag} {item['code']:<5} {item['path']}\n        {item['message']}")
        print(f"\n{len(report.errors)} error / {len(report.warnings)} warning")

    if report.errors or (args.strict and report.warnings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
