"""按客户端导出：同一份技能/插件/连接器，产出各家 agent 要的目录形状。

技能已经收敛到 Agent Skills 标准（agentskills.io）的 `SKILL.md`，差异只在「放哪」；
插件走 Agent Plugins 1.0.0 的 `plugin.json` + `mcp.json`；MCP 连接器就是各家
`mcp.json` / `config.toml` 里的 server 条目。

用法：
    python3 scripts/export.py --client all --out dist
    python3 scripts/export.py --client claude-code --out dist
    python3 scripts/export.py --client all --out dist --check      # 只校验能导出，不落盘

客户端：
    hermes       skills/<category>/<name>/ + plugins/<name>/{plugin.json,mcp.json}
    claude-code  .claude/skills/<name>/ + .claude-plugin/plugin.json + .mcp.json
    codex        .agents/skills/<name>/ + .agents/plugins/marketplace.json + .codex/config.toml
    cursor       .cursor/skills/<name>/ + .cursor/mcp.json
    agents-md    单一 AGENTS.md（技能路由表）+ mcp.json，给只读 AGENTS.md 的 agent
    mcp          合并后的 mcp.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import load_connector, load_plugin, load_skill, walk_connectors, walk_plugins, walk_skills  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CLIENTS = ("hermes", "claude-code", "codex", "cursor", "agents-md", "mcp")
IGNORE = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "UPSTREAM.json.bak")


def _load(root: Path) -> dict:
    skills = [load_skill(root, d, rel) for d, rel in walk_skills(root)]
    plugins = [load_plugin(root, d, rel) for d, rel in walk_plugins(root)]
    connectors = [load_connector(root, d, rel) for d, rel in walk_connectors(root)]
    catalog_path = root / "catalog" / "plugins.json"
    catalog = []
    if catalog_path.is_file():
        try:
            payload = json.loads(catalog_path.read_text(encoding="utf-8"))
            catalog = payload.get("plugins") or []
        except Exception:
            catalog = []
    return {"skills": skills, "plugins": plugins, "connectors": connectors, "catalog": catalog}


def _safe_names(skills) -> dict[str, str]:
    """扁平目录下的名字冲突处理：同名不同来源时用 `<source>--<name>`。"""
    seen: dict[str, int] = {}
    for skill in skills:
        seen[skill.name] = seen.get(skill.name, 0) + 1
    mapping = {}
    for skill in skills:
        if seen[skill.name] > 1:
            mapping[skill.path] = f"{skill.source.replace('vendor:', '')}--{skill.name}".replace("/", "-")
        else:
            mapping[skill.path] = skill.name
    return mapping


def _copy_tree(src: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest, ignore=IGNORE)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _mcp_servers(connectors, flavor: str = "canonical") -> dict:
    # Agent Plugins 用 "streamable-http"；Claude Code / Cursor 的 mcp.json 用 "http"
    type_map = {"streamable-http": "http"} if flavor in ("claude-code", "cursor") else {}
    servers = {}
    for conn in connectors:
        server = dict(conn.get("mcp_server") or {})
        if not server:
            continue
        server["type"] = type_map.get(server.get("type"), server.get("type"))
        servers[conn["slug"]] = server
    return servers


def export_hermes(data: dict, out: Path, root: Path) -> list[str]:
    written = []
    for skill in data["skills"]:
        dest = out / "skills" / skill.category / skill.name
        _copy_tree(root / skill.path, dest)
        written.append(str(dest.relative_to(out)))
    for plugin in data["plugins"]:
        dest = out / "plugins" / plugin["name"]
        _copy_tree(root / plugin["path"], dest)
        written.append(str(dest.relative_to(out)))
    return written


def _flat_skills(data: dict, out: Path, root: Path, subdir: str) -> list[str]:
    written, names = [], _safe_names(data["skills"])
    for skill in data["skills"]:
        dest = out / subdir / names[skill.path]
        _copy_tree(root / skill.path, dest)
        written.append(str(dest.relative_to(out)))
    return written


def export_claude_code(data: dict, out: Path, root: Path) -> list[str]:
    written = _flat_skills(data, out, root, ".claude/skills")
    skills_by_id = {f"{s.category}/{s.name}": s for s in data["skills"]}
    for plugin in data["plugins"]:
        dest = out / ".claude-plugin" / "plugins" / plugin["name"]
        _copy_tree(root / plugin["path"], dest)
        for ref in plugin.get("skills", []):
            skill = skills_by_id.get(ref)
            if skill:
                _copy_tree(root / skill.path, dest / "skills" / skill.name)
        servers = {k: v for k, v in _mcp_servers(data["connectors"], "claude-code").items()
                   if k in plugin.get("connectors", [])}
        if servers:
            _write_json(dest / ".mcp.json", {"mcpServers": servers})
        written.append(str(dest.relative_to(out)))
    servers = _mcp_servers(data["connectors"], "claude-code")
    if servers:
        _write_json(out / ".mcp.json", {"mcpServers": servers})
        written.append(".mcp.json")
    return written


def export_codex(data: dict, out: Path, root: Path) -> list[str]:
    written = _flat_skills(data, out, root, ".agents/skills")
    skills_by_id = {f"{s.category}/{s.name}": s for s in data["skills"]}
    marketplace = {"plugins": []}
    for plugin in data["plugins"]:
        dest = out / ".codex-plugin" / "plugins" / plugin["name"]
        _copy_tree(root / plugin["path"], dest)
        for ref in plugin.get("skills", []):
            skill = skills_by_id.get(ref)
            if skill:
                _copy_tree(root / skill.path, dest / "skills" / skill.name)
        marketplace["plugins"].append({
            "name": plugin["name"],
            "description": plugin["description"],
            "path": str(dest.relative_to(out)),
        })
        written.append(str(dest.relative_to(out)))
    if marketplace["plugins"]:
        _write_json(out / ".agents/plugins/marketplace.json", marketplace)
        written.append(".agents/plugins/marketplace.json")

    servers = _mcp_servers(data["connectors"])
    if servers:
        lines = []
        for slug, server in servers.items():
            lines.append(f"[mcp_servers.{slug}]")
            if server.get("url"):
                lines.append(f'url = "{server["url"]}"')
            if server.get("command"):
                args = ", ".join(f'"{a}"' for a in server.get("args", []))
                lines.append(f'command = "{server["command"]}"')
                if args:
                    lines.append(f"args = [{args}]")
            lines.append("")
        (out / ".codex").mkdir(parents=True, exist_ok=True)
        (out / ".codex/config.toml").write_text("\n".join(lines), encoding="utf-8")
        written.append(".codex/config.toml")
    return written


def export_cursor(data: dict, out: Path, root: Path) -> list[str]:
    written = _flat_skills(data, out, root, ".cursor/skills")
    servers = _mcp_servers(data["connectors"], "cursor")
    if servers:
        _write_json(out / ".cursor/mcp.json", {"mcpServers": servers})
        written.append(".cursor/mcp.json")
    return written


def _trim(text: str, limit: int = 140) -> str:
    flat = " ".join(str(text).split()).replace("|", "\\|")
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _agents_md(data: dict) -> str:
    lines = [
        "# AGENTS.md — koven-skills",
        "",
        "本文件由 `scripts/export.py` 生成。技能正文按需加载，这里只做路由。",
        "",
        "## 技能",
        "",
        "| 技能 | 分类 | 用途 | 路径 |",
        "|---|---|---|---|",
    ]
    for skill in sorted(data["skills"], key=lambda s: s.path):
        lines.append(f"| `{skill.name}` | {skill.category} | {_trim(skill.description)} | `{skill.path}` |")
    if data["plugins"]:
        lines += ["", "## 插件", "", "| 插件 | 说明 | 打包技能 | 路径 |", "|---|---|---|---|"]
        for plugin in data["plugins"]:
            lines.append(f"| `{plugin['name']}` | {_trim(plugin['description'])} "
                         f"| {', '.join(plugin.get('skills', [])) or '—'} | `{plugin['path']}` |")
    if data["connectors"]:
        lines += ["", "## 连接器（MCP）", "", "| 连接器 | 分类 | 传输 | 端点 | 认证 |", "|---|---|---|---|---|"]
        for conn in data["connectors"]:
            endpoint = conn.get("url") or conn.get("command") or ""
            lines.append(f"| `{conn['slug']}` | {conn['category']} | {conn['transport']} | `{endpoint}` | {conn.get('auth', '')} |")
    lines += [
        "",
        "## 安装",
        "",
        "```bash",
        "# 技能：复制到对应客户端的技能目录",
        "cp -r <export>/skills/*       ~/.claude/skills/      # Claude Code",
        "cp -r <export>/skills/*       ~/.agents/skills/      # Codex / Cursor（共享目录）",
        "cp -r <export>/skills/*       <hermes_home>/skills/  # Hermes",
        "# 连接器：把 mcp.json / config.toml 合并进客户端配置",
        "```",
        "",
    ]
    return "\n".join(lines)


def export_agents_md(data: dict, out: Path, root: Path) -> list[str]:
    (out / "AGENTS.md").write_text(_agents_md(data), encoding="utf-8")
    servers = _mcp_servers(data["connectors"])
    written = ["AGENTS.md"]
    if servers:
        _write_json(out / "mcp.json", {"mcpServers": servers})
        written.append("mcp.json")
    return written


def export_mcp(data: dict, out: Path, root: Path) -> list[str]:
    servers = _mcp_servers(data["connectors"])
    _write_json(out / "mcp.json", {"mcpServers": servers})
    return ["mcp.json"]


EXPORTERS = {
    "hermes": export_hermes,
    "claude-code": export_claude_code,
    "codex": export_codex,
    "cursor": export_cursor,
    "agents-md": export_agents_md,
    "mcp": export_mcp,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", action="append", default=[], choices=list(CLIENTS) + ["all"])
    ap.add_argument("--out", default="dist")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--check", action="store_true", help="导出到临时目录并验证，不落盘")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    clients = CLIENTS if (not args.client or "all" in args.client) else tuple(args.client)
    data = _load(root)

    out_root = Path(tempfile.mkdtemp(prefix="koven-export-")) if args.check else Path(args.out).resolve()
    summary = {}
    for client in clients:
        out = out_root / client
        out.mkdir(parents=True, exist_ok=True)
        written = EXPORTERS[client](data, out, root)
        if data["catalog"]:
            _write_json(out / "plugins-catalog.json", {
                "count": len(data["catalog"]),
                "note": "外部插件：按 repo + sha 安装，代码不镜像到本仓库",
                "plugins": data["catalog"],
            })
            written.append("plugins-catalog.json")
        _write_json(out / "manifest.json", {
            "client": client,
            "skills": len(data["skills"]),
            "plugins": len(data["plugins"]),
            "connectors": len(data["connectors"]),
            "catalog_plugins": len(data["catalog"]),
            "files": written,
        })
        summary[client] = len(written)
        print(f"{client:<12} → {out}  ({len(written)} 项)")

    if args.check:
        print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
