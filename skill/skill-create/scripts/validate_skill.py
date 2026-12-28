#!/usr/bin/env python3
"""校验技能目录：SKILL.md、frontmatter 规范、agents/openai.yaml、可选目录、evals。纯标准库。

校验规则对齐 agentskills.io 规范（name/description/license/compatibility/
metadata/allowed-tools）；本项目的源码 / 运行副本约定见 ../references/operations.md。
"""

import argparse
import json
import sys
from pathlib import Path

from skillmd import (
    ALLOWED_FIELDS,
    MAX_BODY_LINES,
    MAX_COMPATIBILITY_LEN,
    MAX_DESCRIPTION_LEN,
    MAX_NAME_LEN,
    NAME_RE,
    parse_frontmatter,
)
from openai_yaml import validate_file as validate_openai_yaml
from validate_evals import MIN_SOURCE_CASES, validate_evals_json

SCALAR_TYPES = (str, int, float, bool)
VALIDATION_PROFILES = ("source", "runtime")


def required_skill_files(profile: str = "source", *, require_trigger: bool = False) -> tuple[str, ...]:
    """生命周期必需文件的唯一清单；未知模式不能静默降级。"""
    if profile not in VALIDATION_PROFILES:
        raise ValueError(f"未知校验模式: {profile!r}")
    files = ["SKILL.md", "agents/openai.yaml"]
    if profile == "source":
        files.append("evals/evals.json")
    if require_trigger:
        files.append("evals/trigger.json")
    return tuple(files)


def validate_skill(
    root: Path, *, profile: str = "source", require_trigger: bool = False
) -> tuple[list[str], list[str]]:
    """返回 (错误列表, 警告列表)。源码需测试集，运行副本允许不携带测试集。"""
    required = required_skill_files(profile, require_trigger=require_trigger)
    errors: list[str] = []
    warnings: list[str] = []

    if not root.is_dir():
        return [f"不是目录: {root}"], []

    errors.extend(f"缺少必需文件: {name}" for name in required if not (root / name).is_file())
    md = root / "SKILL.md"
    if not md.is_file():
        return errors, warnings

    try:
        text = md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return errors + [f"SKILL.md 无法读取为 UTF-8: {md}: {exc}"], warnings

    fields, parse_error = parse_frontmatter(text)
    if parse_error:
        return errors + [f"frontmatter 解析失败: {parse_error}"], warnings

    unknown = sorted(set(fields) - ALLOWED_FIELDS)
    if unknown:
        errors.append(
            "frontmatter 含未知字段: "
            f"{', '.join(unknown)}；允许: {', '.join(sorted(ALLOWED_FIELDS))}"
        )

    name = fields.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("缺少必填字段 name")
    else:
        name = name.strip()
        if len(name) > MAX_NAME_LEN:
            errors.append(f"name 过长（{len(name)} > {MAX_NAME_LEN}）")
        if not NAME_RE.match(name):
            errors.append(f"name 必须是小写字母/数字/连字符（kebab-case）: {name!r}")
        if name.startswith("-") or name.endswith("-") or "--" in name:
            errors.append(f"name 不能以连字符开头/结尾或含连续连字符: {name!r}")
        if name != root.name:
            errors.append(f"name（{name!r}）必须等于目录名（{root.name!r}）")

    description = fields.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append("缺少必填字段 description")
    else:
        description = description.strip()
        if len(description) > MAX_DESCRIPTION_LEN:
            errors.append(f"description 过长（{len(description)} > {MAX_DESCRIPTION_LEN}）")
        if "<" in description or ">" in description:
            errors.append("description 不能包含 < 或 >")

    if "license" in fields:
        license_val = fields["license"]
        if not isinstance(license_val, str) or not license_val.strip():
            errors.append("license 必须是非空字符串")
        elif len(license_val) > 100:
            warnings.append("license 建议保持简短（许可证名或捆绑许可证文件名）")

    if "compatibility" in fields:
        compat = fields["compatibility"]
        if not isinstance(compat, str) or not compat.strip():
            errors.append("compatibility 必须是非空字符串")
        elif len(compat) > MAX_COMPATIBILITY_LEN:
            errors.append(f"compatibility 过长（{len(compat)} > {MAX_COMPATIBILITY_LEN}）")

    metadata = fields.get("metadata")
    if metadata is not None:
        if not isinstance(metadata, dict):
            errors.append("metadata 必须是键值映射（如 metadata:\n  key: value）")
        else:
            for key, value in metadata.items():
                if not isinstance(key, str) or not key.strip():
                    errors.append(f"metadata 键必须是字符串: {key!r}")
                if not isinstance(value, SCALAR_TYPES):
                    errors.append(
                        f"metadata.{key} 的值必须是标量（字符串/数字/布尔）: {value!r}"
                    )

    if "allowed-tools" in fields:
        tools = fields["allowed-tools"]
        if not isinstance(tools, str) or not tools.strip():
            errors.append("allowed-tools 必须是非空字符串（空格分隔的预批准工具列表）")

    for sub in ("scripts", "references", "assets"):
        path = root / sub
        if path.exists():
            if not path.is_dir():
                errors.append(f"{sub}/ 存在但不是目录")
            elif not any(path.iterdir()):
                errors.append(f"{sub}/ 目录存在但为空")

    if (root / "agents" / "openai.yaml").is_file():
        openai_errors, openai_warnings = validate_openai_yaml(root)
        errors.extend(openai_errors)
        warnings.extend(openai_warnings)

    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is not None:
        body_lines = len(lines) - end - 1
        if body_lines > MAX_BODY_LINES:
            warnings.append(
                f"SKILL.md 正文 {body_lines} 行，超过建议的 {MAX_BODY_LINES} 行"
                "（渐进披露，细节放 references/）"
            )

    evals_path = root / "evals" / "evals.json"
    if (root / "evals").exists() and not (root / "evals").is_dir():
        errors.append("evals/ 存在但不是目录")
    if evals_path.exists():
        eval_errors, eval_warnings = validate_evals_json(
            evals_path, skill_name=name or root.name,
            min_cases=MIN_SOURCE_CASES if profile == "source" else 1,
        )
        errors.extend(f"evals: {item}" for item in eval_errors)
        warnings.extend(f"evals: {item}" for item in eval_warnings)

    trigger_path = root / "evals" / "trigger.json"
    if trigger_path.exists():
        try:
            trigger_data = json.loads(trigger_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            errors.append(f"evals/trigger.json 无法解析: {exc}")
        else:
            from trigger_eval import validate_trigger_set

            trigger_errors, trigger_warnings = validate_trigger_set(
                trigger_data, skill_name=name or root.name
            )
            errors.extend(f"trigger: {item}" for item in trigger_errors)
            warnings.extend(f"trigger: {item}" for item in trigger_warnings)

    return errors, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="校验技能目录结构（对齐 agentskills.io 规范）")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument("--profile", choices=VALIDATION_PROFILES, default="source",
                        help="source 要求源码测试集；runtime 用于安装包 / 运行副本")
    parser.add_argument("--require-trigger", action="store_true", help="额外要求触发测试集存在")
    args = parser.parse_args()

    root = Path(args.skill_path)
    errors, warnings = validate_skill(root, profile=args.profile, require_trigger=args.require_trigger)

    for item in warnings:
        print(f"警告: {item}")
    if errors:
        print("校验失败:")
        for item in errors:
            print(f"  - {item}")
        sys.exit(1)
    print(f"校验通过: {root}")


if __name__ == "__main__":
    main()
