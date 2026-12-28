#!/usr/bin/env python3
"""产物完整性校验：把“完整产物要求”从文字变成可执行检查。

复用 validate_skill 的 source / runtime 规则；trigger 默认可选。
scripts/、references/、assets/ 按任务类型用 --require-* 强制。
结果（missing/errors/warnings）写进 materialize 事件，供评分与人工确认。

用法：
    python scripts/verify_deliverable.py <skill-root>
    python scripts/verify_deliverable.py <skill-root> --require-scripts --require-assets
    python scripts/verify_deliverable.py <skill-root> --json
"""

import argparse
import json
import sys
from pathlib import Path

from validate_skill import VALIDATION_PROFILES, required_skill_files, validate_skill


def verify_deliverable(
    root: Path,
    *,
    profile: str = "source",
    require_trigger: bool = False,
    require_scripts: bool = False,
    require_references: bool = False,
    require_assets: bool = False,
) -> dict:
    """返回 {ok, missing, errors, warnings}。"""
    missing = [
        name for name in required_skill_files(profile, require_trigger=require_trigger)
        if not (root / name).is_file()
    ]
    errors, warnings = validate_skill(root, profile=profile, require_trigger=require_trigger)

    checks = {
        "scripts": require_scripts,
        "references": require_references,
        "assets": require_assets,
    }
    for name, required in checks.items():
        path = root / name
        exists = path.is_dir() and any(path.iterdir())
        if required and not exists:
            missing.append(f"{name}/")

    return {
        "ok": not missing and not errors,
        "missing": missing,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="校验技能产物完整性")
    parser.add_argument("skill_root", help="技能目录路径")
    parser.add_argument("--profile", choices=VALIDATION_PROFILES, default="source",
                        help="源码用 source（默认）；运行副本用 runtime")
    parser.add_argument("--require-trigger", action="store_true", help="额外要求触发测试集存在")
    parser.add_argument("--require-scripts", action="store_true", help="强制 scripts/ 非空")
    parser.add_argument("--require-references", action="store_true", help="强制 references/ 非空")
    parser.add_argument("--require-assets", action="store_true", help="强制 assets/ 非空")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    result = verify_deliverable(
        Path(args.skill_root),
        profile=args.profile,
        require_trigger=args.require_trigger,
        require_scripts=args.require_scripts,
        require_references=args.require_references,
        require_assets=args.require_assets,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"完整产物校验: {'通过' if result['ok'] else '未通过'}")
        for item in result["missing"]:
            print(f"  缺少: {item}")
        for item in result["errors"]:
            print(f"  错误: {item}")
        for item in result["warnings"]:
            print(f"  提示: {item}")
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
