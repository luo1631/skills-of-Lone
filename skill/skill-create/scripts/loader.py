#!/usr/bin/env python3
"""技能加载器（参考实现）：从唯一的 index.json 读取技能元数据与启用态。

用法：
    python scripts/loader.py <技能根> --print-catalog   # 发现层：启用技能的 name+description
    python scripts/loader.py <技能根> --skill <name>    # 加载层：某技能的 SKILL.md 全文
    python scripts/loader.py <技能根> --list            # 仅列出启用技能名

作为模块调用：
    from loader import catalog, skill_md
    catalog(Path(".."), scope="default")  -> [{"name", "description", "path"}, ...]
    skill_md(Path(".."), "skill-create") -> SKILL.md 全文

过滤规则：
- metadata.template 的技能不进入目录
- enabled=false 的技能不进入目录
"""

import argparse
import json
import sys
from pathlib import Path


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def catalog(root: Path, scope: str = "default") -> list[dict]:
    """返回启用技能的元数据列表（用于注入 agent 系统提示）。"""
    index = read_json(root / "index.json")

    enabled = []
    for skill in index.get("skills", []):
        if skill.get("metadata", {}).get("template") in (True, "true", "True"):
            continue
        if not skill.get("enabled"):
            continue
        if scope and scope not in (skill.get("scope") or []):
            continue
        enabled.append(
            {
                "name": skill["name"],
                "description": skill.get("description", ""),
                "path": skill.get("path", ""),
            }
        )
    return enabled


def skill_md(root: Path, name: str) -> str:
    """返回指定技能的 SKILL.md 全文（触发后注入上下文的第二层）。"""
    index = read_json(root / "index.json")
    entry = next((s for s in index.get("skills", []) if s["name"] == name), None)
    if entry is None:
        raise KeyError(f"索引中找不到技能: {name}")

    skill_dir = (root / entry["path"]).resolve()
    if not skill_dir.is_relative_to(root.resolve()):
        raise ValueError(f"技能路径越界: {entry['path']}")
    return (skill_dir / "SKILL.md").read_text(encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="技能加载器（参考实现）")
    parser.add_argument("skills_root", help="技能根目录")
    parser.add_argument("--scope", default="default", help="启用范围（默认 default）")
    parser.add_argument("--list", action="store_true", help="仅列出启用技能名")
    parser.add_argument("--print-catalog", action="store_true", help="输出启用技能元数据（系统提示片段）")
    parser.add_argument("--skill", help="输出指定技能的 SKILL.md 全文")
    args = parser.parse_args()

    root = Path(args.skills_root)
    if not (root / "index.json").exists():
        print(f"错误: {root} 下没有 index.json（先运行 build_index.py）")
        sys.exit(1)

    if args.skill:
        try:
            print(skill_md(root, args.skill))
        except (KeyError, ValueError) as exc:
            print(f"错误: {exc}")
            sys.exit(1)
        return

    items = catalog(root, scope=args.scope)
    if args.list:
        for item in items:
            print(item["name"])
        return

    if args.print_catalog:
        for item in items:
            print(f"- {item['name']}: {item['description']}")
        return

    print(json.dumps(items, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
