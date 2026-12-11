"""从模板脚手架一个新技能。

用法：
    python3 scripts/new_skill.py --category web3 --name near-intents --description "Use when ..."
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "SKILL.md.tmpl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--category", required=True, help="分类目录，如 web3 / research")
    ap.add_argument("--name", required=True, help="技能名（小写 kebab-case，与目录名一致）")
    ap.add_argument("--description", required=True, help="一句话描述（≤60 字符）")
    ap.add_argument("--tags", default="", help="逗号分隔")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    target = ROOT / "skills" / args.category / args.name
    skill_md = target / "SKILL.md"
    if skill_md.exists() and not args.force:
        print(f"已存在：{skill_md}", file=sys.stderr)
        return 1

    tags = [t.strip() for t in args.tags.split(",") if t.strip()] or [args.category]
    text = TEMPLATE.read_text(encoding="utf-8")
    text = (text.replace("{{NAME}}", args.name)
                .replace("{{DESCRIPTION}}", args.description)
                .replace("{{CATEGORY}}", args.category)
                .replace("{{TAGS}}", ", ".join(tags)))
    target.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(text, encoding="utf-8")
    (target / "references").mkdir(exist_ok=True)
    print(f"已创建 {skill_md.relative_to(ROOT)}")
    print("下一步：编辑 SKILL.md → python3 scripts/validate.py → python3 scripts/build_index.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
