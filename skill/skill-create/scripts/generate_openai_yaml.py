#!/usr/bin/env python3
"""生成 / 校验技能的 agents/openai.yaml（Codex/OpenAI UI 适配）。纯标准库。

用法：
    python scripts/generate_openai_yaml.py <skill-path>
    python scripts/generate_openai_yaml.py <skill-path> --interface display_name="技能创建器"
    python scripts/generate_openai_yaml.py <skill-path> --check

行为：
- 从 SKILL.md frontmatter 推导缺省值：display_name=name 标题化、short_description=
  description 首句（<=64 字符）、default_prompt 引用 frontmatter 的实际 $<name>
- --interface key=value 覆盖字段（key 属于 display_name / short_description / default_prompt）
- 已存在 openai.yaml 时局部更新 interface，保留 policy/dependencies 和未知字段
- --check：只检查当前 adapter 文件和 frontmatter；默认严格拒绝旧 $skill-name 占位符
"""

import argparse
import sys
from pathlib import Path

from openai_yaml import (
    REQUIRED_INTERFACE_FIELDS,
    derive_interface,
    contains_prompt_token,
    parse_openai_yaml,
    prompt_token,
    replace_prompt_token,
    render_yaml,
    update_interface_yaml,
    validate_interface,
)
from skillmd import parse_frontmatter


def load_frontmatter(skill_path: Path) -> dict:
    md = skill_path / "SKILL.md"
    if not md.is_file():
        print(f"错误: {skill_path} 不是技能目录（缺少 SKILL.md）")
        sys.exit(1)
    fields, err = parse_frontmatter(md.read_text(encoding="utf-8"))
    if err:
        print(f"错误: {md} {err}")
        sys.exit(1)
    if not fields.get("name") or not fields.get("description"):
        print("错误: SKILL.md frontmatter 缺少 name 或 description")
        sys.exit(1)
    return fields


def parse_overrides(raw: list[str]) -> dict:
    overrides: dict[str, str] = {}
    for item in raw:
        key, _, value = item.partition("=")
        key = key.strip()
        if key not in REQUIRED_INTERFACE_FIELDS:
            print(
                f"错误: --interface 键必须是 {REQUIRED_INTERFACE_FIELDS}，收到 {key!r}"
            )
            sys.exit(1)
        overrides[key] = value
    return overrides


def main() -> None:
    parser = argparse.ArgumentParser(description="生成/校验 agents/openai.yaml")
    parser.add_argument("skill_path", help="技能目录路径")
    parser.add_argument(
        "--interface",
        action="append",
        default=[],
        metavar="key=value",
        help="覆盖字段（可重复，如 --interface display_name='技能创建器'）",
    )
    parser.add_argument(
        "--force", action="store_true", help="重新推导 interface 字段，仍保留其它 YAML 字段"
    )
    parser.add_argument(
        "--check", action="store_true", help="只校验现有文件是否合法/最新，不写入"
    )
    parser.add_argument(
        "--allow-placeholder",
        action="store_true",
        help="--check 兼容旧 $skill-name 占位符并给出迁移警告",
    )
    args = parser.parse_args()

    skill_path = Path(args.skill_path)
    target = skill_path / "agents" / "openai.yaml"
    overrides = parse_overrides(args.interface)
    frontmatter = load_frontmatter(skill_path)
    skill_name = str(frontmatter["name"]).strip()

    if args.check:
        if not target.is_file():
            print(f"错误: 缺少 {target}（运行 scripts/generate_openai_yaml.py 生成）")
            sys.exit(1)
        data, errors = parse_openai_yaml(target.read_text(encoding="utf-8"))
        if errors:
            for item in errors:
                print(f"  - {item}")
            sys.exit(1)
        interface_errors = validate_interface(
            data.get("interface") or {},
            skill_name=skill_name,
            allow_placeholder=args.allow_placeholder,
        )
        if interface_errors:
            for item in interface_errors:
                print(f"  - {item}")
            sys.exit(1)
        if args.allow_placeholder:
            prompt = (data.get("interface") or {}).get("default_prompt") or ""
            if isinstance(prompt, str) and contains_prompt_token(prompt, "skill-name"):
                print(
                    f"警告: interface.default_prompt 使用旧占位符 {prompt_token('skill-name')!r}；"
                    f"请迁移为 {prompt_token(skill_name)!r}"
                )
        print(f"openai.yaml 最新且合法: {target}")
        return

    existing_text: str | None = None
    existing_interface: dict = {}
    if target.is_file():
        try:
            existing_text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"错误: 无法读取 {target}: {exc}")
            sys.exit(1)
        data, errors = parse_openai_yaml(existing_text)
        if errors:
            for item in errors:
                print(f"  - {item}")
            print("错误: 现有 openai.yaml 无法安全局部更新，原文件保持不变")
            sys.exit(1)
        existing_interface = data.get("interface") or {}

    merged = {
        key: overrides.get(key) or (existing_interface.get(key) if not args.force else "") or ""
        for key in REQUIRED_INTERFACE_FIELDS
    }
    old_prompt = merged.get("default_prompt") or ""
    if (
        existing_text is not None
        and not args.force
        and isinstance(old_prompt, str)
        and skill_name != "skill-name"
        and contains_prompt_token(old_prompt, "skill-name")
    ):
        merged["default_prompt"] = replace_prompt_token(
            old_prompt, prompt_token("skill-name"), prompt_token(skill_name)
        )
    interface = derive_interface(frontmatter, merged)
    interface_errors = validate_interface(interface, skill_name=skill_name)
    if interface_errors:
        for item in interface_errors:
            print(f"  - {item}")
        print("错误: interface 不符合当前技能契约，原文件保持不变")
        sys.exit(1)
    if existing_text is None:
        rendered = render_yaml(interface)
    else:
        try:
            rendered = update_interface_yaml(existing_text, interface)
        except ValueError as exc:
            print(f"错误: {exc}；原文件保持不变")
            sys.exit(1)
    parsed, parse_errors = parse_openai_yaml(rendered)
    final_errors = parse_errors + validate_interface(parsed.get("interface") or {}, skill_name=skill_name)
    if final_errors:
        for item in final_errors:
            print(f"  - {item}")
        print("错误: 局部更新后的 openai.yaml 未通过校验，原文件保持不变")
        sys.exit(1)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8")
    print(f"已生成: {target}")
    for key in REQUIRED_INTERFACE_FIELDS:
        print(f"  {key}: {interface[key]}")


if __name__ == "__main__":
    main()
