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
    KNOWN_KEYS, MAX_BUNDLE_BYTES, MAX_FILE_BYTES, MAX_FILES, NAME_RE,
    load_skill, source_for_path, walk_skills,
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
    desc = raw_fm.get("description")
    if not desc:
        report.error("E005", rel, "frontmatter 缺少 description")
    else:
        length = len(str(desc))
        if length > 160:
            report.warn("W006", rel, f"description 过长（{length} 字符），建议 ≤60 字符、正文再展开")
        if "\n" in str(desc):
            report.error("E005b", rel, "description 必须单行")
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


def run(root: Path = ROOT) -> Report:
    report = Report()
    seen: dict[str, str] = {}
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

        identifier = f"{skill.category}/{skill.name}"
        if identifier in seen:
            report.error("E013", rel, f"identifier {identifier!r} 与 {seen[identifier]} 冲突（同名且同 category）")
        else:
            seen[identifier] = rel

        _, _, _, _ = source_for_path(rel, root)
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
