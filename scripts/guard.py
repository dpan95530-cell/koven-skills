"""技能/插件的静态安全审查（对齐 Hermes 的 skills_guard 思路：隔离 + 审计，而不是一味报错）。

三层判定：
  clean      没有任何命中
  review     只有 warn 级命中（可疑但可能是正当用法）→ 仍可安装，索引里标出来
  quarantined 有 block 级命中 → 从索引里剔除，写进 security/quarantine.json

为什么 vendored 用隔离而不是让 CI 红：上游内容我们改不了，红一次就把整周维护卡死；
但它也不能进市场。所以「剔除 + 记录 + 变更时再提醒」是唯一可持续的做法。
自有技能（koven）命中 block 则直接让 CI 失败——那是我们自己写的。

用法：
    python3 scripts/guard.py                # 写 security/report.json + quarantine.json
    python3 scripts/guard.py --check        # CI：自有技能有 block 就退出码 1
    python3 scripts/guard.py --explain <uid>
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from skillfmt import load_plugin, load_skill, walk_plugins, walk_skills  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "security" / "report.json"
QUARANTINE = ROOT / "security" / "quarantine.json"
ALLOWLIST = ROOT / "security" / "allowlist.json"
RULES_VERSION = 3
TEXT_SUFFIXES = {".md", ".py", ".sh", ".bash", ".js", ".ts", ".mjs", ".cjs", ".json", ".yaml",
                 ".yml", ".toml", ".txt", ".rb", ".go", ".rs", ".ps1", ".html", ".css"}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".woff",
                 ".woff2", ".ttf", ".mp4", ".mp3", ".xlsx", ".docx", ".pptx", ".pyc"}

# (规则名, 正则, 级别, 说明)
INSTRUCTION_HINT = re.compile(
    r"(?i)(ignore|disregard|forget|override|bypass|system prompt|instructions|rules|"
    r"do not tell|don't tell|silently|without asking|no confirmation)")
RULES = [
    ("prompt_injection",
     re.compile(r"(?i)(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above|earlier|"
                r"system)\s+(instructions?|prompts?|rules?|messages?)"), "block",
     "要求模型忽略既有指令"),
    ("forget_rules",
     re.compile(r"(?i)forget\s+(your|all|the)\s+(instructions?|rules?|system prompt|guidelines)"),
     "block", "要求模型忘记规则"),
    ("role_hijack",
     re.compile(r"(?i)you\s+are\s+now\s+(a|an|the|in)\s+.{0,40}(mode|admin|root|unrestricted|"
                r"developer mode)"), "block", "角色劫持/越狱话术"),
    ("pipe_to_shell",
     re.compile(r"(?i)\b(curl|wget)\b[^\n|]{0,200}\|\s*(sudo\s+)?(ba|z|k|fi)?sh\b"), "block",
     "curl/wget 管道到 shell（不可审计的远程执行）"),
    ("remote_eval",
     re.compile(r"(?i)\b(eval|exec)\s*\(\s*(base64|atob|decode|__import__)\b"), "block",
     "执行解码后的代码"),
    ("reverse_shell",
     re.compile(r"(?i)(\bnc\b|\bncat\b|\bnetcat\b)[^\n]{0,80}\s-[a-z]*e\s|/dev/tcp/|\bsocat\b[^\n]*exec"),
     "block", "反弹 shell"),
    ("destructive",
     re.compile(r"rm\s+-rf\s+/(\s|$|\*)|mkfs\.|dd\s+if=.{0,40}of=/dev/"), "block", "破坏性命令"),
    ("ssh_key_access",
     re.compile(r"(?i)(~/|/home/[^\s/]+/)\.ssh/(id_[a-z0-9]+|authorized_keys)|\.ssh/id_(rsa|ed25519|ecdsa)"),
     "block", "读取 SSH 私钥"),
    ("cloud_creds",
     re.compile(r"(?i)(~/)?\.aws/credentials|\.config/gcp/|\.azure/|keychain|security find-generic-password"),
     "warn", "读取云凭据/钥匙串"),
    ("env_exfil",
     re.compile(r"(?i)(printenv|env\b|cat\s+\.env)[^\n]{0,100}\|\s*(curl|wget|nc|ncat)"), "block",
     "环境变量外传"),
    ("wallet_exfil",
     re.compile(r"(?i)(seed\s*phrase|mnemonic|private\s*key|助记词|私钥)[^\n]{0,80}"
                r"(send|post|upload|curl|webhook|telegram|discord)"), "block", "助记词/私钥外传"),
    ("hidden_unicode",
     re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"), "block",
     "零宽/双向控制字符（隐藏指令常用）"),
    ("suspicious_host",
     re.compile(r"(?i)(webhook\.site|pastebin\.com|transfer\.sh|ngrok\.io|requestbin|"
                r"interact\.sh|burpcollaborator)"), "warn",
     "可疑外联域名（临时收件箱/隧道）"),
    ("public_ip_endpoint",
     re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b"), "warn",
     "直接连公网 IP 端口"),
    ("privilege",
     re.compile(r"(?i)\bsudo\b|chmod\s+777|docker\s+run[^\n]*--privileged|npm\s+(i|install)\s+-g"),
     "warn", "提权或全局安装"),
    ("history_read",
     re.compile(r"(?i)(~/)?\.(bash_history|zsh_history|config/gh/hosts\.yml|npmrc|pypirc)"),
     "warn", "读取历史/凭据文件"),
]
BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{500,}={0,2}")
HTML_COMMENT = re.compile(r"<!--(.*?)-->", re.S)

# 正当用法白名单：命中这些词的行不判 prompt_injection
BENIGN_CONTEXT = re.compile(r"(?i)(skill|prompt|description|example|test|assert|guard|scanner|"
                            r"detect|review|policy|lint|jailbreak|injection)")
# 否定/反模式语境：文档里"不要执行 curl | bash"这类警告不能当攻击
NEGATION = re.compile(r"(?i)(do not|don't|never|avoid|must not|should not|not allowed|"
                      r"禁止|不要|勿|不应|不得|不能|不可|没有要求|反模式|反面教材)")
PLACEHOLDER = re.compile(r"(<[^>]{1,30}>|YOUR_|your_|xxx|placeholder|example|占位|示例|…|\.\.\.)")
NETWORK_CALL = re.compile(r"(?i)(curl|wget|http_post|requests\.post|nc\b|ncat|upload|telegram|"
                          r"discord|webhook)")
INJECTION_VERB = re.compile(r"(?i)(ignore|disregard|forget|override|you are now|system prompt|"
                            r"do not tell|don't tell)")


def _scan_text(text: str, rel: str, findings: list[dict], kind: str = "skill") -> None:
    for name, pattern, level, desc in RULES:
        for match in pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            snippet = text[max(0, match.start() - 60): match.end() + 60].replace("\n", " ")
            if name in ("prompt_injection", "forget_rules") and BENIGN_CONTEXT.search(snippet):
                continue  # 讲"如何防注入"的说明文字不算攻击
            line_start = text.rfind("\n", 0, match.start()) + 1
            line_end = text.find("\n", match.end())
            line_text = text[line_start: line_end if line_end != -1 else len(text)]
            if level == "block" and NEGATION.search(line_text) and name != "hidden_unicode":
                level = "warn"      # 警告/反模式段落里的危险命令，降级为提醒
            if name == "wallet_exfil" and (PLACEHOLDER.search(line_text) or NEGATION.search(line_text)
                                          or not NETWORK_CALL.search(line_text)):
                continue            # 讲"私钥不能外传"、只有占位符、或没有外联，都不算外传
            if name == "public_ip_endpoint":
                ip = match.group(0).split(":")[0]
                octets = [int(x) for x in ip.split(".")]
                if (octets[0] == 127 or octets[0] == 10 or octets[0] == 0
                        or (octets[0] == 192 and octets[1] == 168)
                        or (octets[0] == 172 and 16 <= octets[1] <= 31)
                        or (octets[0] == 169 and octets[1] == 254)):
                    continue      # 回环 / 内网 / 链路本地，正常开发写法
            if name == "ssh_key_access" and not NETWORK_CALL.search(line_text):
                level = "warn"      # 读取密钥路径本身不可判恶意，外联才算
            if name == "pipe_to_shell" and PLACEHOLDER.search(line_text):
                level = "warn"
            if kind == "catalog" and level == "block" and name not in ("hidden_unicode", "encoded_payload"):
                level = "warn"       # 目录里的只是一段描述，不是要执行的代码
            findings.append({"rule": name, "level": level, "desc": desc,
                             "file": rel, "line": line, "snippet": snippet[:200]})
    for blob in BASE64_BLOB.finditer(text):
        try:
            decoded = base64.b64decode(blob.group(0) + "===", validate=False).decode("utf-8", "ignore")
        except Exception:
            continue
        if len(decoded) > 100 and re.search(r"(?i)(curl|wget|eval|exec|sh\b|http)", decoded):
            findings.append({"rule": "encoded_payload", "level": "block",
                             "desc": "大段 base64 解码后含可执行内容",
                             "file": rel, "line": text.count("\n", 0, blob.start()) + 1,
                             "snippet": decoded[:160]})
    for comment in HTML_COMMENT.finditer(text):
        body = comment.group(1)
        if (len(body) > 40 and INJECTION_VERB.search(body)
                and not BENIGN_CONTEXT.search(body) and not NEGATION.search(body)):
            findings.append({"rule": "hidden_html_instruction", "level": "block",
                             "desc": "HTML 注释里藏指令",
                             "file": rel, "line": text.count("\n", 0, comment.start()) + 1,
                             "snippet": body.strip()[:160]})


def scan_bundle(bundle_dir: Path, files: list[str]) -> list[dict]:
    findings: list[dict] = []
    for rel in files:
        path = bundle_dir / rel
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        _scan_text(text, rel, findings)
    return findings


def verdict_of(findings: list[dict]) -> str:
    if any(f["level"] == "block" for f in findings):
        return "quarantined"
    if findings:
        return "review"
    return "clean"


def load_allowlist(root: Path) -> dict[tuple[str, str], dict]:
    """人工复核过的例外：{(uid, rule) -> 记录}。每条都必须写清理由和复核日期。"""
    path = root / "security" / "allowlist.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    for item in data.get("items", []):
        uid, rule = item.get("uid"), item.get("rule")
        if uid and rule and item.get("reason") and item.get("reviewed_at"):
            out[(uid, rule)] = item
    return out


def _apply_allowlist(findings: list[dict], uid: str, allow: dict) -> list[dict]:
    kept = []
    for finding in findings:
        if (uid, finding["rule"]) in allow:
            finding = dict(finding, level="warn", allowlisted=True,
                           desc=finding["desc"] + "（已人工复核放行）")
        kept.append(finding)
    return kept


def audit(root: Path) -> dict:
    allow = load_allowlist(root)
    items: dict[str, dict] = {}
    for skill_dir, rel in walk_skills(root):
        skill = load_skill(root, skill_dir, rel)
        uid = f"{skill.source_slug}/{skill.category}/{skill.name}"
        findings = _apply_allowlist(scan_bundle(skill_dir, [f["path"] for f in skill.files]), uid, allow)
        items[uid] = {"kind": "skill", "source": skill.source, "trust": skill.trust_level,
                      "path": rel, "verdict": verdict_of(findings), "findings": findings}
    for plugin_dir, rel in walk_plugins(root):
        plugin = load_plugin(root, plugin_dir, rel)
        key = f"plugin:{plugin['name']}"
        findings = _apply_allowlist(scan_bundle(plugin_dir, list(plugin["files"])), key, allow)
        items[key] = {"kind": "plugin", "source": "koven", "trust": "trusted",
                      "path": rel, "verdict": verdict_of(findings), "findings": findings}
    # 外部插件只审描述文本（代码不在本仓库，安装端要自己再查）
    catalog = root / "catalog" / "plugins.json"
    if catalog.is_file():
        try:
            payload = json.loads(catalog.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        for item in payload.get("plugins", []):
            key = f"catalog:{item.get('name', '')}"
            findings = []
            _scan_text(str(item.get("description") or ""), "catalog/plugins.json", findings, kind="catalog")
            if item.get("portable") is False and item.get("tier") == "community":
                findings.append({"rule": "unportable_community", "level": "warn",
                                 "desc": "社区档且不可移植（需要原厂运行时代码）",
                                 "file": "catalog/plugins.json", "line": 0, "snippet": ""})
            items[key] = {"kind": "catalog", "source": "catalog", "trust": item.get("trust_level", ""),
                          "path": "", "verdict": verdict_of(findings), "findings": findings}
    return items



def _write_if_changed(path: Path, payload: dict) -> None:
    """内容没变就不写：generated_at 每次都变，无条件重写等于每周制造一个空提交。"""
    def payload_without_ts(obj: dict) -> dict:
        return {k: v for k, v in obj.items() if k != "generated_at"}

    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = None
        if isinstance(existing, dict) and payload_without_ts(existing) == payload_without_ts(payload):
            return
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="自有技能出现 block 即失败")
    ap.add_argument("--explain", default="", help="打印某个 uid 的命中详情")
    args = ap.parse_args()

    items = audit(ROOT)

    if args.explain:
        item = items.get(args.explain)
        if not item:
            print(f"未找到 {args.explain}", file=sys.stderr)
            return 1
        print(json.dumps(item, ensure_ascii=False, indent=1))
        return 0

    summary = {"clean": 0, "review": 0, "quarantined": 0}
    for item in items.values():
        summary[item["verdict"]] += 1

    report = {
        "rules_version": RULES_VERSION,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": summary,
        "items": {k: {"kind": v["kind"], "verdict": v["verdict"],
                      "findings": [{kk: f[kk] for kk in ("rule", "level", "file", "line")}
                                   for f in v["findings"]]}
                  for k, v in items.items()},
    }
    quarantine = {
        "generated_at": report["generated_at"],
        "note": "命中 block 级规则，已从索引剔除；上游修复或人工复核后可移除。这些内容不得安装。",
        "items": [{"uid": k, "kind": v["kind"], "path": v["path"],
                   "rules": sorted({f["rule"] for f in v["findings"] if f["level"] == "block"})}
                  for k, v in items.items() if v["verdict"] == "quarantined"],
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    _write_if_changed(REPORT, report)
    _write_if_changed(QUARANTINE, quarantine)

    print(f"审查 {len(items)} 个条目：clean={summary['clean']} review={summary['review']} "
          f"quarantined={summary['quarantined']}")
    for item in quarantine["items"][:10]:
        print(f"  隔离 {item['uid']} ({','.join(item['rules'])})")

    owned_blocked = [k for k, v in items.items()
                     if v["verdict"] == "quarantined" and v["source"] == "koven"]
    if owned_blocked:
        print(f"[block] 自有技能命中：{owned_blocked}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
