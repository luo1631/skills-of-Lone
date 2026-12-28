#!/usr/bin/env python3
"""校验技能目录下的 evals/evals.json。纯标准库。"""

import argparse
import json
import sys
from pathlib import Path, PureWindowsPath

SKILL_TYPES = {"design", "engineering", "document", "data", "generic"}
MIN_SOURCE_CASES = 1
V2_SCHEMA_VERSION = 2
LIGHT_SCHEMA_VERSION = 3
V2_QUALITY_KEYS = ("任务完成度", "正确性", "可用性与可维护性", "证据可验证性")
FIVE_LEVEL_SUITE = "a-e"
DIFFICULTIES = tuple("ABCDE")


def input_discovery_paths(item: dict) -> tuple[Path, list[Path]] | None:
    """Validate how a task exposes its declared inputs to a filesystem executor."""
    if "input_discovery" not in item:
        return None
    discovery = item["input_discovery"]
    if not isinstance(discovery, dict) or set(discovery) != {"root", "entrypoints"}:
        raise ValueError("input_discovery 必须包含 root 与 entrypoints")
    if item.get("requires_tools") is not True:
        raise ValueError("input_discovery 需要声明 requires_tools=true")

    def relative(value) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("input_discovery 路径必须为非空字符串")
        path = Path(value)
        windows = PureWindowsPath(value)
        if not path.parts or path.is_absolute() or windows.anchor or ".." in windows.parts:
            raise ValueError(f"input_discovery 路径必须在指定目录内: {value}")
        return path

    root = relative(discovery["root"])
    values = discovery["entrypoints"]
    if not isinstance(values, list) or not values:
        raise ValueError("input_discovery.entrypoints 必须是非空路径数组")
    entrypoints = [relative(value) for value in values]
    raw_files = item.get("files", [])
    if not isinstance(raw_files, list) or not raw_files:
        raise ValueError("input_discovery 必须通过 files 声明输入文件")
    files = {relative(value) for value in raw_files}
    if any(path == root or not path.is_relative_to(root) for path in files):
        raise ValueError("input_discovery 的所有 files 必须位于 root 下")
    if len(entrypoints) != len(set(entrypoints)) or any(root / path not in files for path in entrypoints):
        raise ValueError("input_discovery.entrypoints 必须唯一，且位于 root 下的已声明 files 中")
    return root, entrypoints


def validate_evals_json(
    evals_path: Path, skill_name: str | None = None, *, min_cases: int = 1
) -> tuple[list[str], list[str]]:
    """校验格式，返回 (错误列表, 警告列表)；源码门禁显式传入最少用例数。"""
    if min_cases < 1:
        raise ValueError("min_cases 必须至少为 1")
    errors: list[str] = []
    warnings: list[str] = []

    if not evals_path.is_file():
        return [f"缺少文件: {evals_path}"], []

    try:
        data = json.loads(evals_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"evals.json 不是合法 JSON: {exc}"], []
    except UnicodeDecodeError:
        return [f"evals.json 不是合法 UTF-8: {evals_path}"], []

    if not isinstance(data, dict):
        return ["evals.json 顶层必须是 JSON 对象"], []

    if (
        "skill_name" not in data
        or not isinstance(data["skill_name"], str)
        or not data["skill_name"].strip()
    ):
        errors.append("缺少 skill_name（字符串，必须等于技能的 name）")
    elif skill_name and data["skill_name"] != skill_name:
        errors.append(
            f"skill_name（{data['skill_name']!r}）与技能 name（{skill_name!r}）不一致"
        )

    schema_declared = "schema_version" in data
    schema_version = data.get("schema_version")
    if schema_declared and (type(schema_version) is not int or schema_version not in (V2_SCHEMA_VERSION, LIGHT_SCHEMA_VERSION)):
        errors.append("schema_version 只能省略（兼容 v1）或为整数 2、3")
    is_v2 = schema_declared and schema_version == V2_SCHEMA_VERSION
    is_light = schema_version == LIGHT_SCHEMA_VERSION

    top_skill_type = data.get("skill_type", "generic")
    if not isinstance(top_skill_type, str) or top_skill_type not in SKILL_TYPES:
        errors.append(
            f"顶层 skill_type 必须是 {sorted(SKILL_TYPES)} 之一（可选，默认 generic）"
        )
        top_skill_type = "generic"

    purpose = data.get("purpose")
    if purpose is not None and (not isinstance(purpose, str) or not purpose.strip()):
        errors.append("顶层 purpose 必须是非空字符串（可选：一句话说明该技能的使命）")

    five_level = data.get("suite") == FIVE_LEVEL_SUITE
    evals = data.get("evals")
    if not isinstance(evals, list) or len(evals) < min_cases:
        errors.append(f"evals 必须是包含至少 {min_cases} 个用例的数组")

    if isinstance(evals, list):
        seen_ids: set = set()
        levels = []
        for idx, item in enumerate(evals):
            prefix = f"evals[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} 必须是对象")
                continue

            eid = item.get("id")
            if type(eid) is not int:
                errors.append(f"{prefix}.id 必须是整数")
            elif eid in seen_ids:
                errors.append(f"{prefix}.id 重复: {eid}")
            else:
                seen_ids.add(eid)

            if five_level:
                level = item.get("difficulty")
                if level not in DIFFICULTIES:
                    errors.append(f"{prefix}.difficulty 必须是 A、B、C、D 或 E")
                else:
                    levels.append(level)

            name = item.get("name")
            if name is not None and (not isinstance(name, str) or not name.strip()):
                errors.append(f"{prefix}.name 必须是非空字符串（可选）")

            for field in ("prompt", "expected_output"):
                value = item.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{prefix}.{field} 必须是非空字符串")

            expectations = item.get("expectations")
            if is_light and "expectations" not in item:
                pass  # The expected output is enough to start a test.
            elif not isinstance(expectations, list) or not expectations:
                errors.append(f"{prefix}.expectations 必须是非空字符串数组")
            else:
                for j, exp in enumerate(expectations):
                    if not isinstance(exp, str) or not exp.strip():
                        errors.append(f"{prefix}.expectations[{j}] 必须是非空字符串")

            for field in ("files", "reference_files"):
                paths = item.get(field, [])
                if field == "reference_files" and field not in item:
                    continue
                if not isinstance(paths, list):
                    errors.append(f"{prefix}.{field} 必须是路径数组")
                    continue
                for f in paths:
                    if not isinstance(f, str) or not f.strip():
                        errors.append(f"{prefix}.{field} 中的路径必须是非空字符串")
                        continue
                    path = Path(f)
                    # Absolute paths, traversal, and symlinks escaping the skill
                    # root are never valid eval inputs.
                    if path.is_absolute() or ".." in path.parts:
                        errors.append(f"{prefix}.{field} 路径越界或不是技能内相对路径: {f}")
                        continue
                    if field == "reference_files" and (
                        not path.parts or path.parts[0] not in {"references", "assets", "agents"}
                    ):
                        errors.append(
                            f"{prefix}.reference_files 只能位于 references/assets/agents: {f}"
                        )
                        continue
                    root = evals_path.parent.parent.resolve()
                    resolved = (root / path).resolve()
                    try:
                        resolved.relative_to(root)
                    except ValueError:
                        errors.append(f"{prefix}.{field} 路径逃逸技能目录: {f}")
                        continue
                    if not resolved.is_file():
                        errors.append(f"{prefix}.{field} 引用的文件不存在: {f}")

            try:
                input_discovery_paths(item)
            except ValueError as exc:
                errors.append(f"{prefix}.{exc}")

            if is_v2:
                preconditions = item.get("preconditions")
                if (
                    not isinstance(preconditions, list)
                    or not preconditions
                    or not all(isinstance(value, str) and value.strip() for value in preconditions)
                ):
                    errors.append(f"{prefix}.preconditions 必须是非空字符串列表")
                if type(item.get("requires_tools")) is not bool:
                    errors.append(f"{prefix}.requires_tools 必须是 bool")
                criteria = item.get("quality_criteria")
                if not isinstance(criteria, dict) or set(criteria) != set(V2_QUALITY_KEYS):
                    errors.append(
                        f"{prefix}.quality_criteria 必须恰好包含四个标准键: {', '.join(V2_QUALITY_KEYS)}"
                    )
                else:
                    for key in V2_QUALITY_KEYS:
                        values = criteria[key]
                        if (
                            not isinstance(values, list)
                            or not values
                            or not all(isinstance(value, str) and value.strip() for value in values)
                        ):
                            errors.append(
                                f"{prefix}.quality_criteria[{key}] 必须是非空字符串列表"
                            )
            if is_light:
                if "preconditions" in item and not _strings(item["preconditions"]):
                    errors.append(f"{prefix}.preconditions 必须是字符串列表")
                if "requires_tools" in item and type(item["requires_tools"]) is not bool:
                    errors.append(f"{prefix}.requires_tools 必须是 bool")
                criteria = item.get("quality_criteria", {})
                if not isinstance(criteria, dict) or any(
                    not key.strip() or not _strings(values) or not values for key, values in criteria.items()
                ):
                    errors.append(f"{prefix}.quality_criteria 必须把具体质量项映射到非空验收条件列表")

            skill_type = item.get("skill_type", top_skill_type)
            if not isinstance(skill_type, str) or skill_type not in SKILL_TYPES:
                errors.append(
                    f"{prefix}.skill_type 必须是 {sorted(SKILL_TYPES)} 之一"
                    "（可选，继承顶层默认值）"
                )
        if five_level and (len(evals) != len(DIFFICULTIES) or sorted(levels) != list(DIFFICULTIES)):
            errors.append("a-e 套件须恰好五道主用例，A 至 E 各一道")

    return errors, warnings


def _strings(value):
    return isinstance(value, list) and all(isinstance(entry, str) and entry.strip() for entry in value)


def main() -> None:
    parser = argparse.ArgumentParser(description="校验技能目录下的 evals/evals.json")
    parser.add_argument("skill_path", help="技能目录路径")
    args = parser.parse_args()

    root = Path(args.skill_path)
    evals_path = root / "evals" / "evals.json"
    errors, warnings = validate_evals_json(evals_path)

    for item in warnings:
        print(f"警告: {item}")
    if errors:
        print("校验失败:")
        for item in errors:
            print(f"  - {item}")
        sys.exit(1)
    print(f"校验通过: {evals_path}")


if __name__ == "__main__":
    main()
