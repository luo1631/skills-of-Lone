#!/usr/bin/env python3
"""生成 evals/evals.json 骨架；触发集按需生成（纯标准库）。

用法：
    python scripts/init_evals.py <skill-path>               # 只生成 evals.json（已存在则跳过）
    python scripts/init_evals.py <skill-path> --force       # 覆盖
    python scripts/init_evals.py <skill-path> --with-trigger  # 同时生成 trigger.json
"""

import argparse
import json
import sys
from pathlib import Path

from skillmd import parse_frontmatter
from validate_evals import DIFFICULTIES, FIVE_LEVEL_SUITE, LIGHT_SCHEMA_VERSION

LEVEL_TASKS = (
    "基础路径，核对明确输入下的最低可用交付",
    "常见任务，将一个业务条件落到实际结果",
    "辨别相近情形，按材料选择适用证据或方法",
    "处理冲突、缺证或多项约束，保留有效边界",
    "迁移到新输入或环境，验收完整交付",
)


def read_skill_name(skill_path: Path) -> str:
    md = skill_path / "SKILL.md"
    if not md.exists():
        print(f"错误: {skill_path} 不是技能目录（缺少 SKILL.md）")
        sys.exit(1)
    fields, err = parse_frontmatter(md.read_text(encoding="utf-8"))
    if err:
        print(f"错误: SKILL.md {err}")
        sys.exit(1)
    return fields.get("name", skill_path.name)


def build_evals(skill_name: str) -> dict:
    return {
        "skill_name": skill_name,
        "schema_version": LIGHT_SCHEMA_VERSION,
        "suite": FIVE_LEVEL_SUITE,
        "evals": [
            {
                "id": index,
                "difficulty": level,
                "name": task,
                "prompt": "",
                "expected_output": "",
                "files": [],
            }
            for index, (level, task) in enumerate(zip(DIFFICULTIES, LEVEL_TASKS, strict=True), 1)
        ],
    }


def build_trigger(skill_name: str) -> dict:
    # Leave both queries empty so placeholders never count as test data.
    return {
        "skill_name": skill_name,
        "queries": [
            {"id": 1, "query": "", "should_trigger": True},
            {"id": 2, "query": "", "should_trigger": False},
        ],
    }


def write_if_absent(path: Path, content: str, force: bool) -> None:
    if path.exists() and not force:
        print(f"跳过（已存在）: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"已生成: {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成技能测试集骨架")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的测试集")
    trigger = parser.add_mutually_exclusive_group()
    trigger.add_argument("--with-trigger", action="store_true", help="额外生成 trigger.json 骨架")
    trigger.add_argument("--no-trigger", action="store_true", help="兼容旧命令：只生成 evals.json（默认）")
    args = parser.parse_args()

    skill_path = Path(args.skill_path)
    skill_name = read_skill_name(skill_path)

    evals_path = skill_path / "evals" / "evals.json"
    write_if_absent(
        evals_path,
        json.dumps(build_evals(skill_name), ensure_ascii=False, indent=2) + "\n",
        args.force,
    )

    if args.with_trigger:
        trigger_path = skill_path / "evals" / "trigger.json"
        write_if_absent(
            trigger_path,
            json.dumps(build_trigger(skill_name), ensure_ascii=False, indent=2) + "\n",
            args.force,
        )

    print("\n每题填写真实用户请求与可复核的完成结果，按需添加输入文件，再校验。")
    print("  python scripts/validate_evals.py <skill-path>")
    print("  python scripts/validate_skill.py <skill-path>")


if __name__ == "__main__":
    main()
